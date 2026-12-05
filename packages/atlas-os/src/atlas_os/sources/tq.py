"""通达信本地 TQ（D15：用户自己电脑上的通达信，不经过股海星图平台）。

主进程这一侧：管 TQ 子进程（tq_worker.py）、解析原始字段、核对单位和来源时钟。
- 来源时钟：扩展行情有时刻（HqDate + HqTime）就用它；没有时刻（2026-12 实测这一版通达信就没有）就看推送：
  行情日是今天、且通达信 pushed_ago 秒前刚推送过这只，来源时钟 = 取数时刻 − pushed_ago；
  两样都没有的不用（不能证明是最新的，同平台 2026-10 的教训）；
- 只问本地证券表里有的代码（问不存在的代码 TQ 要等 3 秒）；
- 盘中常驻订阅的上证指数 90 秒没有推送：换一个新的子进程（通达信重启后原进程收不到推送），最多 5 分钟一次；
- 单位：快照的成交量按「手」、成交额按「万元」（通达信的惯例），再用「成交额 ÷ 成交量 落在最低到最高价之间」核对，
  核对不上就报 invalid，不猜；
- 没启用（没有锚点文件）、通达信没开：报结构化错误，路由会退避、转问下一个来源。
"""
from __future__ import annotations

import itertools
import json
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from atlas_core.clock import BEIJING, MarketClock
from atlas_core.errors import DataError, SourceFailed

from .base import Component, Health, Quote, volume_in_shares
from .tencent import _f

ANCHOR_TEXT = ("# 股海星图开源版连接通达信 TQ 用的锚点文件：通达信按这个文件认出是哪个程序连进来。\n"
               "# 里面没有代码。删掉它，股海星图开源版就取不到 TQ 行情（可以在本机设置里重新启用）。\n")


def to_entity(symbol: str) -> str:
    return symbol[2:] + "." + symbol[:2].upper()


def anchor_path(tdx_root: str, anchor: str) -> Path | None:
    return Path(tdx_root) / "PYPlugins" / "user" / anchor if tdx_root else None


def tq_status(tdx_root: str, anchor: str) -> dict:
    """启用前后的检查：通达信目录里有没有 TQ、锚点文件在不在。"""
    if not tdx_root:
        return {"available": False, "enabled": False, "message": "还没有设置通达信目录"}
    plug = Path(tdx_root) / "PYPlugins"
    has = any((plug / d / "tqcenter.py").exists() for d in ("sys", "user"))
    if not has:
        return {"available": False, "enabled": False, "message": "这个通达信没有 TQ（PYPlugins 里没有 tqcenter.py），换带 TQ 的版本才能用"}
    a = anchor_path(tdx_root, anchor)
    return {"available": True, "enabled": a.exists(), "anchor": str(a),
            "message": "" if a.exists() else "还没启用：点「启用通达信 TQ」"}


def parse_row(sym: str, row: dict, fetched: datetime, source: str = "tq") -> Quote | DataError:
    if row.get("error"):
        return DataError("source_failed", f"TQ 取这只出错：{row['error']}", source)
    snap, more = row.get("snap") or {}, row.get("more") or {}
    day, hm = str(more.get("HqDate") or ""), str(more.get("HqTime") or "")
    if len(hm) == 5 and hm.isdigit():
        hm = "0" + hm                                        # 93005 → 093005
    ev = {"hq_date": more.get("HqDate"), "hq_time": more.get("HqTime"), "pushed_ago": row.get("pushed_ago")}
    if len(day) == 8 and day.isdigit() and len(hm) == 6 and hm.isdigit():
        try:
            sa = datetime.strptime(day + hm, "%Y%m%d%H%M%S").replace(tzinfo=BEIJING)
        except ValueError:
            return DataError("unverified_clock", "TQ 的行情时刻格式不对", source, ev)
    else:
        ago = _f(row.get("pushed_ago"))
        if ago is None or ago < 0 or day != fetched.astimezone(BEIJING).strftime("%Y%m%d"):
            return DataError("unverified_clock", "TQ 报价只有日期、通达信也没推送过，不能证明是最新的", source, ev)
        sa = datetime.fromtimestamp(fetched.timestamp() - ago, BEIJING)
    nums = [_f(snap.get(k)) for k in ("Now", "LastClose", "Open", "Max", "Min", "Volume", "Amount")]
    if any(v is None for v in nums):
        return DataError("invalid", "TQ 报价字段缺失", source)
    c, pc, o, h, l, vol, amt_w = nums
    amt = round(amt_w * 10_000.0, 2)                        # 万元 → 元（去掉浮点尾数）
    vs = volume_in_shares(sym, vol, amt, l, h, 100.0)
    if vs is None:
        return DataError("invalid", "成交量和成交额对不上（单位不明）", source)
    return Quote(sym, c, pc, o, h, l, vs[0], amt, source, sa, fetched, upstream="tqcenter",
                 flags=("volume_unit_corrected",) if vs[1] else ())


@dataclass
class TqQuotes(Component):
    name: str = "tq"
    provides: frozenset = frozenset({"quote", "index"})
    max_batch: int = 100
    min_interval: float = 1.0
    tdx_root: str = ""
    anchor: str = "guhai_atlas_os.py"
    timeout: float = 15.0
    clock: MarketClock = field(default_factory=MarketClock)
    log_path: Path | None = None
    known: Callable[[list[str]], set] | None = None      # 本地证券表里有哪些（没有的不问 TQ）
    phase_of: Callable[[], str] | None = None           # 现在的市场状态（判断推送该不该有）
    silent_after: float = 90.0
    restart_gap: float = 300.0
    subs: dict = field(default_factory=dict)            # 子进程最近一次报的订阅状态
    restarts: int = 0
    _last_restart: float = field(default=-1e9, repr=False)
    _proc: subprocess.Popen | None = field(default=None, repr=False)
    _out: queue.Queue | None = field(default=None, repr=False)
    _ids: itertools.count = field(default_factory=lambda: itertools.count(1), repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # ---------------------------------------------------------------- 子进程
    def _spawn(self) -> None:
        st = tq_status(self.tdx_root, self.anchor)
        if not st["enabled"]:
            raise DataError("not_enabled", st["message"] or "通达信 TQ 没有启用", self.name)
        cmd = [sys.executable, "-m", "atlas_os.sources.tq_worker", "--tdx", self.tdx_root, "--anchor", self.anchor]
        flags = 0
        if os.name == "nt":
            flags = 0x08000000 | 0x00004000                 # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS
        err = open(self.log_path, "ab") if self.log_path else subprocess.DEVNULL   # noqa: SIM115
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                                          creationflags=flags, env={**os.environ, "OPENBLAS_NUM_THREADS": "1"})
        finally:
            if err is not subprocess.DEVNULL:
                err.close()
        q: queue.Queue = queue.Queue()

        def pump(f, q=q):
            for line in iter(f.readline, b""):
                q.put(line)
            q.put(None)                                     # 子进程退出

        threading.Thread(target=pump, args=(self._proc.stdout,), daemon=True, name="tq-worker-out").start()
        self._out = q

    def close(self) -> None:
        p, self._proc = self._proc, None
        if p is not None:
            try:
                p.stdin.close()
                p.wait(3)
            except Exception:  # noqa: BLE001
                p.kill()

    def _call(self, op: str, **kw) -> dict:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._spawn()
            rid = next(self._ids)
            try:
                self._proc.stdin.write((json.dumps({"id": rid, "op": op, **kw}) + "\n").encode())
                self._proc.stdin.flush()
            except OSError:
                self.close()
                raise SourceFailed("TQ 子进程已退出", self.name) from None
            end = time.monotonic() + self.timeout
            while True:
                left = end - time.monotonic()
                try:
                    line = self._out.get(timeout=max(0.05, left)) if left > 0 else None
                except queue.Empty:
                    line = None
                if line is None:                            # 超时或子进程退出：重启它，下次再试
                    self.close()
                    raise SourceFailed("TQ 没有按时回应", self.name)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue                                # 原生库往标准输出打的杂讯，跳过
                if msg.get("id") != rid:
                    continue
                if not msg.get("ok"):
                    e = msg.get("error") or {}
                    self.close()                            # 连接类错误：下次重新拉起子进程再连
                    raise DataError(e.get("code") or "tq_failed", e.get("message") or "TQ 出错", self.name)
                return msg.get("data") or {}

    # ---------------------------------------------------------------- 组件接口
    def _watch(self, subs: dict) -> None:
        """盘中常驻订阅的指数一直没推送：推送断了（多半是通达信重启过），换新的子进程。"""
        self.subs = subs or {}
        if self.phase_of is None or self.phase_of() != "live":
            return
        since, ago = self.subs.get("since"), self.subs.get("pinned_ago")
        if since is None or since < self.silent_after or (ago is not None and ago <= self.silent_after):
            return
        now = time.monotonic()
        if now - self._last_restart < self.restart_gap:
            return
        self._last_restart = now
        self.restarts += 1
        with self._lock:
            self.close()

    def fetch_quotes(self, symbols: list[str]) -> dict[str, Quote | DataError]:
        ok = self.known(symbols) if self.known else set(symbols)
        out: dict[str, Quote | DataError] = {s: DataError("missing", "本地证券表里没有这只，不问 TQ", self.name)
                                             for s in symbols if s not in ok}
        want = {to_entity(s): s for s in symbols if s in ok}
        if not want:
            return out
        data = self._call("quotes", codes=list(want))
        fetched = self.clock.now()
        for row in data.get("rows") or []:
            sym = want.get(str(row.get("code")))
            if sym:
                out[sym] = (DataError("missing", "TQ 取不到这只（不存在或已退市）", self.name) if row.get("error") == "empty"
                            else parse_row(sym, row, fetched, self.name))
        for s in want.values():
            out.setdefault(s, DataError("missing", "TQ 没有返回这只证券", self.name))
        self._watch(data.get("subs"))
        return out

    def health(self) -> Health:
        t0 = time.perf_counter()
        try:
            d = self._call("health")
        except DataError as e:
            return Health(False, None, {"error": e.code, "message": e.message})
        ms = round((time.perf_counter() - t0) * 1000, 1)
        self._watch(d.get("subs"))
        s = d.get("subs") or {}
        return Health(bool(d.get("hq_date")), ms, {"hq_date": d.get("hq_date"), "hq_time": d.get("hq_time"),
                                                    "pushes": s.get("pushes"), "pinned_ago": s.get("pinned_ago"),
                                                    "subscribed": s.get("active"), "restarts": self.restarts})
