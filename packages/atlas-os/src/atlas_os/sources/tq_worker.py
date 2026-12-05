"""TQ 子进程：连用户自己电脑上的通达信（通达信官方的 tqcenter.py），取报价的原始字段和推送时刻。

为什么单独一个进程：tqcenter 要加载通达信的原生库（TPythClient.dll）、要 pandas；原生库出问题只会让这个子进程退出，
本地网关不受影响（主进程会在退避后重新拉起它）。通达信每天开盘前会自己重启，之后在原进程里重连常常收不到推送，
新进程就正常（用户 tdx-sidecar 2026-10 的实测），所以主进程发现盘中没推送了就换一个新的子进程。

- tqcenter.py 是通达信的代码，不随开源版分发，运行时从用户的通达信目录（PYPlugins/sys、PYPlugins/user）加载；
- tq.initialize 的参数必须是通达信 PYPlugins/user 里的一个文件（通达信按它认出是哪个程序连进来；同名只能连一个），
  这个「锚点文件」由用户在本机设置里点「启用通达信 TQ」时创建；
- 绝不启动、停止或登录通达信；通达信没开就如实报错。

来源时钟：这一版 TQ 的快照没有时刻、扩展行情只有行情日（HqDate），证明不了是最新的。所以订阅这些证券的推送
（subscribe_hq，最多 100 只），记下每只最近一次推送的时刻：通达信刚推送过，说明这一价在那一刻是新的。
没推送过的如实带回 pushed_ago=None，主进程不会用它。

协议：标准输入每行一个请求 {"id", "op": "quotes"|"health"|"raw", "codes": ["600519.SH", ...]}，
标准输出每行一个结果 {"id", "ok": true, "data": ...} 或 {"id", "ok": false, "error": {"code", "message"}}。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from collections import OrderedDict

# 报价用到的原始字段（快照 + 扩展行情里的行情日和时刻）。单位在主进程里核对，这里原样带回。
SNAP_KEYS = ("Now", "LastClose", "Open", "Max", "Min", "Volume", "Amount")
MORE_KEYS = ("HqDate", "HqTime")
PINNED = "000001.SH"            # 常驻订阅：上证指数盘中几秒一推，用来判断推送还在不在
SUB_LIMIT = 100                 # tqcenter 的订阅上限
IDLE = 120.0                    # 多久没人问就退订
BAD_TTL = 600.0                 # 取不到快照的代码（不存在、退市）多久内不再问（每次要等 3 秒）

_proto = None                                        # 协议通道（原来的标准输出）


class Subs:
    """订阅登记和推送时刻。tqcenter 的订阅登记是类变量、订阅失败不回滚，这里替它收拾。"""

    def __init__(self, tq):
        self.tq = tq
        self.lock = threading.Lock()
        self.active: set[str] = set()
        self.focus: OrderedDict[str, float] = OrderedDict()   # 代码 → 最近一次被问
        self.pushed: dict[str, float] = {}                     # 代码 → 最近一次推送（monotonic）
        self.since: float | None = None                        # 第一次订阅的时刻
        self.orphans: set[str] = set()                         # 不是这个进程订的、却推过来的（上次没退订干净）
        self.stats = {"subscribe_calls": 0, "failures": 0, "pushes": 0, "orphans_dropped": 0, "last_error": ""}
        # 通达信按锚点名记订阅：上一个子进程被强行结束、没来得及退订的，新连接还会收到推送（2026-12-03 实测），
        # tqcenter 只打印「未注册该代码对应的回调函数」就丢掉。这里先截住，记下来，下次请求时退订。
        orig = getattr(tq, "_data_callback_transfer", None)
        if orig is not None:
            def transfer(data_str, _orig=orig):
                try:
                    code = json.loads(data_str.decode("utf-8") if isinstance(data_str, bytes) else data_str).get("Code")
                except Exception:  # noqa: BLE001
                    code = None
                if code and str(code) not in self.active:
                    self.orphans.add(str(code))
                    return None
                return _orig(data_str)
            tq._data_callback_transfer = transfer

    def on_push(self, data_str):                 # tqcenter 在它的线程里回调
        try:
            code = json.loads(data_str).get("Code") if isinstance(data_str, (str, bytes)) else None
        except Exception:  # noqa: BLE001
            code = None
        if code:
            self.pushed[str(code)] = time.monotonic()
            self.stats["pushes"] += 1

    def _forget(self, codes) -> None:
        drop = set(codes)
        try:
            with self.tq._callback_lock:
                self.tq._sub_hq_update[:] = [c for c in self.tq._sub_hq_update if c not in drop]
        except AttributeError:
            pass

    def _subscribe(self, codes: list[str]) -> None:
        codes = [c for c in codes if c not in self.active]
        if not codes:
            return
        self.stats["subscribe_calls"] += 1
        try:
            ok = self.tq.subscribe_hq(stock_list=codes, callback=self.on_push)
        except Exception as e:  # noqa: BLE001
            ok, self.stats["last_error"] = None, f"subscribe_hq：{type(e).__name__}：{e}"
        if not ok:
            self.stats["failures"] += 1
            self._forget(codes)
            return
        self.active.update(codes)
        if self.since is None:
            self.since = time.monotonic()

    def _unsubscribe(self, codes: list[str]) -> None:
        codes = [c for c in codes if c in self.active and c != PINNED]
        if not codes:
            return
        try:
            self.tq.unsubscribe_hq(stock_list=codes)
        except Exception as e:  # noqa: BLE001
            self.stats["last_error"] = f"unsubscribe_hq：{type(e).__name__}"
        self.active.difference_update(codes)
        for c in codes:
            self.pushed.pop(c, None)

    def touch(self, codes: list[str]) -> None:
        """这批代码记为「有人在看」并订上；超过上限退掉最久没人问的；顺带退订闲了的。"""
        now = time.monotonic()
        with self.lock:
            for c in codes:
                if c != PINNED:
                    self.focus[c] = now
                    self.focus.move_to_end(c)
            drop = [c for c, t in self.focus.items() if now - t > IDLE]
            for c in drop:
                self.focus.pop(c, None)
            while len(self.focus) > SUB_LIMIT - 1:
                drop.append(self.focus.popitem(last=False)[0])
            self._unsubscribe(drop)
            orphans = sorted(self.orphans - self.active)[:50]
            self.orphans.clear()
            if orphans:
                try:
                    self.tq.unsubscribe_hq(stock_list=orphans)
                    self.stats["orphans_dropped"] += len(orphans)
                except Exception as e:  # noqa: BLE001
                    self.stats["last_error"] = f"unsubscribe_hq（遗留）：{type(e).__name__}"
            self._subscribe([PINNED, *[c for c in codes if c in self.focus]])

    def close(self) -> None:
        """正常退出前退订全部，免得通达信还给这个锚点名推送。"""
        with self.lock:
            codes = sorted(self.active)
            if codes:
                try:
                    self.tq.unsubscribe_hq(stock_list=codes)
                except Exception:  # noqa: BLE001
                    pass
            self.active.clear()

    def ago(self, code: str) -> float | None:
        t = self.pushed.get(code)
        return None if t is None or code not in self.active else round(time.monotonic() - t, 2)

    def state(self) -> dict:
        return {"active": len(self.active), "pinned_ago": self.ago(PINNED),
                "since": round(time.monotonic() - self.since, 1) if self.since is not None else None, **self.stats}


def fetch_one(tq, subs: Subs, code: str) -> dict:
    snap = tq.get_market_snapshot(code) or {}
    if not snap.get("Now") and not snap.get("LastClose"):
        return {"code": code, "error": "empty"}
    more = tq.get_more_info(code) or {}
    return {"code": code, "snap": {k: snap.get(k) for k in SNAP_KEYS}, "more": {k: more.get(k) for k in MORE_KEYS},
            "pushed_ago": subs.ago(code)}


def handle(tq, subs: Subs, bad: dict, req: dict) -> dict:
    op = req.get("op")
    if op == "quotes":
        now = time.monotonic()
        codes = [str(c) for c in req.get("codes") or []]
        rows, ok = [], []
        for code in codes:
            if now - bad.get(code, -1e9) < BAD_TTL:
                rows.append({"code": code, "error": "empty"})
                continue
            try:
                row = fetch_one(tq, subs, code)
            except Exception as e:  # noqa: BLE001  一只出错不影响其他
                row = {"code": code, "error": type(e).__name__}
            if row.get("error") == "empty":
                bad[code] = now
            else:
                ok.append(code)
            rows.append(row)
        if ok:
            subs.touch(ok)                            # 取完再订：新订的这次没有推送时刻，下一轮就有
        return {"rows": rows, "subs": subs.state()}
    if op == "raw":                                  # 排查用：一只证券的快照和扩展行情原样带回
        code = str((req.get("codes") or [PINNED])[0])
        return {"snap": tq.get_market_snapshot(code), "more": tq.get_more_info(code), "subs": subs.state()}
    if op == "health":
        more = tq.get_more_info(PINNED) or {}
        subs.touch([])
        return {"hq_date": more.get("HqDate"), "hq_time": more.get("HqTime"), "subs": subs.state()}
    raise ValueError(f"不认识的操作 {op}")


def _out(obj) -> None:
    _proto.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")
    _proto.flush()


def _split_stdout() -> None:
    """tqcenter 和它的原生库会往标准输出打字（「TQ数据接口初始化成功」等）：
    把原来的标准输出留给协议，进程的 1 号文件描述符和 sys.stdout 都改指向标准错误（主进程记到日志）。"""
    global _proto
    _proto = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    os.dup2(2, 1)
    sys.stdout = sys.stderr


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tdx", required=True)
    ap.add_argument("--anchor", required=True)
    a = ap.parse_args(argv)
    _split_stdout()
    plug = os.path.join(a.tdx, "PYPlugins")
    for sub in ("user", "sys"):                      # 后插入的在前：先找 sys（通达信自带的），再找 user
        p = os.path.join(plug, sub)
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    err = None
    tq = None
    try:
        from tqcenter import tq as _tq                # noqa: PLC0415  通达信的代码，只在这里加载
        _tq.initialize(os.path.join(plug, "user", a.anchor))
        tq = _tq
    except ModuleNotFoundError as e:
        err = {"code": "tq_missing", "message": f"缺少 {e.name}：通达信目录里没有 tqcenter，或本机 Python 没装 {e.name}"}
    except Exception as e:  # noqa: BLE001
        err = {"code": "tq_unavailable", "message": f"连不上通达信 TQ（{type(e).__name__}：{e}）。请先打开并登录通达信"}
    subs = Subs(tq) if tq is not None else None
    bad: dict[str, float] = {}
    for line in sys.stdin:
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if err:
            _out({"id": req.get("id"), "ok": False, "error": err})
            continue
        try:
            _out({"id": req.get("id"), "ok": True, "data": handle(tq, subs, bad, req)})
        except Exception as e:  # noqa: BLE001
            _out({"id": req.get("id"), "ok": False, "error": {"code": "tq_failed", "message": f"{type(e).__name__}：{e}"}})
    try:
        if subs is not None:
            subs.close()
        if tq is not None:
            tq.close()
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
