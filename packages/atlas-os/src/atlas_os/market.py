"""连接股海星图市场（O3 第 1 批，方案 5.1、D12、D22–D24）：设备授权（RFC 8628）、令牌保存和续期、解绑。

- 市场地址不内置（D24）：`config.toml` 的 `[market] url`，在「本机设置 → 连接市场」里填；
- 「连接」：向市场要配对码（`/device/v1/code`），界面显示配对码和二维码；后台线程按市场给的间隔轮询 `/device/v1/token`，
  用户在平台网页上授权后拿到刷新令牌（30 天不用失效）和访问令牌（1 小时）；
- 令牌存 `secrets.bin`（DPAPI，名字 `market`），不进业务库、不进备份、日志里不写；访问令牌快到期时自动用刷新令牌换新
  （刷新令牌每次轮换）；市场说授权失效（被吊销、改了密码、30 天没用）时删掉本地令牌，界面提示重新连接；
- 连不上市场时如实报「连不上」，不把已连接显示成未连接，也不删令牌；
- 「解绑」：先请市场吊销这台设备，再删本地令牌；市场连不上也删本地，提示去平台「账号与设备」里再吊销一次。
市场目录、下载（O3 第 2 批，marketplace.py）都经 `request()` / `fetch()` 带上访问令牌去调市场；
插件包的下载链接（`/market/v1/blob/<令牌>`）不用访问令牌，`fetch()` 只认市场地址下的这种路径。
扣费前市场要求同意协议（409 consent_required）时，`request()` 给每份协议加上市场网页上的全文地址 `url`；
用户在本机勾选后 `consent()` 交给市场 `/market/v1/consent` 记录（O3 第 3 批）。
O4 加权限 `publish`（发布作品和插件，publish.py；策略订阅与信号在 signals.py，用 market、buy）：之前连接的设备没有这项权限，
市场回 403 insufficient_scope 时提示解绑后重新连接。`fetch()` 也认作者自己的截图 `/publish/v1/images/<编号>`。
"""
from __future__ import annotations

import json
import platform
import threading
import urllib.error
import urllib.request

from . import __version__
from . import config as config_mod
from .errors import ApiError

VAULT_KEY = "market"
SCOPES = ["market", "buy", "remote", "publish"]
FETCH_PATHS = ("/market/v1/", "/publish/v1/images/")
REFRESH_EARLY = 120             # 访问令牌还剩这么多秒时就换新
ME_TTL = 60                     # 账号概况缓存秒数


def _http(method: str, url: str, body: dict | None, headers: dict, timeout: float) -> tuple[int, dict]:
    """发一个 JSON 请求，返回 (状态码, JSON)。连不上抛 OSError。市场返回的非 JSON 当作出错。"""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "GuhaiAtlasOS/" + __version__, **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read()
    try:
        out = json.loads(raw.decode("utf-8")) if raw else {}
    except ValueError:
        out = {"error": {"code": "bad_response", "message": f"市场返回的不是 JSON（HTTP {code}）"}}
    return code, out if isinstance(out, dict) else {"error": {"code": "bad_response", "message": "市场返回的格式不对"}}


def _http_raw(method: str, url: str, headers: dict, timeout: float, limit: int) -> tuple[int, bytes, str]:
    """取原始字节（作品图片、插件包），返回 (状态码, 字节, Content-Type)。超过 limit 字节抛 ValueError。连不上抛 OSError。"""
    req = urllib.request.Request(url, method=method, headers={"User-Agent": "GuhaiAtlasOS/" + __version__, **headers})
    try:
        r = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        r = e
    with r:
        raw = r.read(limit + 1)
        code, ctype = getattr(r, "status", None) or r.code, r.headers.get("Content-Type") or ""
    if len(raw) > limit:
        raise ValueError(f"市场返回的内容太大（超过 {limit >> 20} MB）")
    return code, raw, ctype


def _err(out: dict) -> tuple[str, str, dict]:
    e = out.get("error") if isinstance(out.get("error"), dict) else {}
    extra = {k: v for k, v in e.items() if k not in ("code", "message")}
    return str(e.get("code") or "market_error"), str(e.get("message") or "市场返回了错误"), extra


class Market:
    def __init__(self, cfg: config_mod.Config, vault, clock, http=None, http_raw=None):
        self.cfg, self.vault, self.clock = cfg, vault, clock
        self.http = http or _http
        self.http_raw = http_raw or _http_raw
        self._lock = threading.RLock()
        self._pending: dict | None = None             # 等待授权：{device_code, user_code, expires_at, interval, path}
        self._error: dict | None = None               # 最近一次连接失败的原因（拒绝、过期、被吊销……）
        self._me: dict | None = None
        self._me_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ 内部
    def _now(self) -> float:
        return self.clock.now().timestamp()

    def _url(self) -> str:
        url = self.cfg.market.url
        if not url:
            raise ApiError("market_unset", "还没填市场地址", 409)
        return url

    def _call(self, method: str, path: str, body=None, token: str | None = None, timeout: float = 10.0) -> tuple[int, dict]:
        headers = {"Authorization": "Bearer " + token} if token else {}
        try:
            return self.http(method, self._url() + path, body, headers, timeout)
        except TimeoutError:                       # 连上了但等不到回复（平台计算慢）：和连不上分开报
            raise ApiError("market_timeout", f"市场 {int(timeout)} 秒没有回复（平台上的计算可能比较慢），稍后再试", 504) from None
        except OSError as e:
            raise ApiError("market_unreachable", "连不上市场（" + (getattr(e, "reason", None) and str(e.reason) or type(e).__name__)
                           + "），检查网络和市场地址", 502) from None

    def device_id(self) -> str:
        """这次连接市场给的设备号（没连接是空串）：按连接分开记的东西用它（如 signals.py 看到哪天）。"""
        t = self._tokens()
        return str((t or {}).get("device_id") or "")

    def _tokens(self) -> dict | None:
        raw = self.vault.get(VAULT_KEY)
        if not raw:
            return None
        try:
            t = json.loads(raw)
        except ValueError:
            return None
        return t if isinstance(t, dict) and t.get("url") == self.cfg.market.url and t.get("refresh") else None

    def _save(self, t: dict) -> None:
        self.vault.put(VAULT_KEY, json.dumps(t))

    def _from_grant(self, out: dict, base: dict | None = None) -> dict:
        t = dict(base or {})
        t.update(url=self.cfg.market.url, refresh=out["refresh_token"], access=out["access_token"],
                 access_exp=self._now() + int(out.get("expires_in") or 3600), device_id=out.get("device_id"),
                 scope=list(out.get("scope") or []))
        t.setdefault("connected_at", self.clock.now().isoformat(timespec="seconds"))
        return t

    def _drop(self, why: str | None) -> None:
        self.vault.delete(VAULT_KEY)
        self._me, self._me_at = None, 0.0
        self._error = {"code": "revoked", "message": why} if why else None

    # ------------------------------------------------------------------ 设置
    def set_settings(self, url=None, device_name=None) -> dict:
        with self._lock:
            m = self.cfg.market
            if url is not None:
                url = url.strip().rstrip("/") if isinstance(url, str) else url
                if url and not config_mod.market_url_ok(url):
                    raise ApiError("bad_value", "市场地址要是 http:// 或 https:// 开头的网址", 400)
                if url != m.url and (self._tokens() or self._pending):
                    raise ApiError("connected", "已经连着现在的市场，先解绑再改地址", 409)
                m.url = url or ""
            if device_name is not None:
                if not isinstance(device_name, str) or len(device_name.strip()) > 40:
                    raise ApiError("bad_value", "设备名最多 40 个字", 400)
                m.device_name = device_name.strip()
            config_mod.save(self.cfg)
            self._error = None
        return self.status()

    def device_name(self) -> str:
        return self.cfg.market.device_name or platform.node() or "我的电脑"

    # ------------------------------------------------------------------ 状态
    def status(self, refresh: bool = False) -> dict:
        m = self.cfg.market
        out = {"url": m.url, "device_name": self.device_name(), "device_name_set": bool(m.device_name)}
        if not m.url:
            return {**out, "state": "unset"}
        with self._lock:
            t, p, err = self._tokens(), self._pending, self._error
        if t:
            out.update(state="connected", device_id=t.get("device_id"), scope=t.get("scope"), connected_at=t.get("connected_at"))
            try:
                out["account"] = self.account(force=refresh)
            except ApiError as e:
                out["account_error"] = e.to_dict()
                if e.code in ("revoked",):
                    return self.status()
            return out
        if p:
            left = max(0, int(p["expires_at"] - self._now()))
            if left > 0:
                return {**out, "state": "pending", "user_code": p["user_code"], "expires_in": left,
                        "verification": m.url + p["path"], "last_error": p.get("last_error")}
        return {**out, "state": "disconnected", "error": err}

    def account(self, force: bool = False) -> dict:
        """市场上的账号概况（昵称、会员到期、积分余额、这台设备的权限）；缓存 60 秒。"""
        if not force and self._me is not None and self._now() - self._me_at < ME_TTL:
            return self._me
        out = self.request("GET", "/device/v1/me")
        self._me, self._me_at = out, self._now()
        return out

    # ------------------------------------------------------------------ 连接（配对）
    def connect(self) -> dict:
        with self._lock:
            if self._tokens():
                raise ApiError("connected", "已经连上市场了", 409)
            code, out = self._call("POST", "/device/v1/code", {"name": self.device_name(), "os": platform.system().lower(),
                                                              "version": __version__, "scopes": SCOPES})
            if code != 200 or "device_code" not in out:
                c, msg, extra = _err(out)
                raise ApiError(c, "市场没给配对码：" + msg, 502 if code >= 500 else 400, **extra)
            self._error = None
            self._pending = {"device_code": out["device_code"], "user_code": out["user_code"],
                             "expires_at": self._now() + int(out.get("expires_in") or 600),
                             "interval": max(1, int(out.get("interval") or 5)),
                             "path": out.get("verification_path") or "/#/device?code=" + out["user_code"]}
            self._start_poll()
        return self.status()

    def cancel(self) -> None:
        with self._lock:
            self._pending = None

    def _start_poll(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll_loop, name="market-pair", daemon=True)
        self._thread.start()

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                p = self._pending
            if not p:
                return
            if self._stop.wait(p["interval"]):
                return
            self.poll_once()

    def poll_once(self) -> str:
        """轮询一次。返回 pending / connected / failed / none。"""
        with self._lock:
            p = self._pending
            if not p:
                return "none"
            if self._now() >= p["expires_at"]:
                self._pending, self._error = None, {"code": "expired_token", "message": "配对码过期了，请重新连接"}
                return "failed"
        try:
            code, out = self._call("POST", "/device/v1/token", {"grant_type": "device_code", "device_code": p["device_code"]})
        except ApiError as e:                                  # 连不上：配对码没过期就接着等
            with self._lock:
                if self._pending is p:
                    p["last_error"] = e.message
            return "pending"
        with self._lock:
            if self._pending is not p:
                return "none"
            if code == 200 and out.get("refresh_token"):
                self._save(self._from_grant(out))
                self._pending, self._error, self._me = None, None, None
                return "connected"
            c, msg, extra = _err(out)
            if c == "authorization_pending":
                p.pop("last_error", None)
                return "pending"
            if c == "slow_down":
                p["interval"] = max(p["interval"] + 5, int(extra.get("interval") or 0))
                return "pending"
            self._pending = None
            self._error = {"code": c, "message": {"access_denied": "在平台上点了「拒绝」",
                                                  "expired_token": "配对码过期了，请重新连接"}.get(c, msg)}
            return "failed"

    # ------------------------------------------------------------------ 令牌
    def access_token(self, force: bool = False) -> str:
        with self._lock:
            t = self._tokens()
            if not t:
                raise ApiError("market_disconnected", "还没连接市场", 409)
            if not force and t.get("access") and float(t.get("access_exp") or 0) - self._now() > REFRESH_EARLY:
                return t["access"]
            code, out = self._call("POST", "/device/v1/token", {"grant_type": "refresh_token", "refresh_token": t["refresh"]})
            if code == 200 and out.get("refresh_token"):
                nt = self._from_grant(out, t)
                self._save(nt)
                return nt["access"]
            c, msg, _ = _err(out)
            if c == "invalid_grant":
                self._drop("授权已失效（在平台上被吊销、改了密码，或 30 天没用），请重新连接")
                raise ApiError("revoked", "授权已失效，请重新连接", 401)
            raise ApiError(c, "续期没成功：" + msg, 502 if code >= 500 else 400)

    def request(self, method: str, path: str, body=None, timeout: float = 15.0) -> dict:
        """带访问令牌调市场；访问令牌被拒时换一次新的再试。出错按市场返回的 code、message 抛 ApiError。"""
        for attempt in (0, 1):
            tok = self.access_token(force=attempt == 1)
            code, out = self._call(method, path, body, tok, timeout)
            if code == 401 and attempt == 0:
                continue
            if 200 <= code < 300:                     # 202：平台还在算（O4 提交策略时的标准回测）
                return out
            c, msg, extra = _err(out)
            if code == 401:
                with self._lock:
                    self._drop("授权已失效，请重新连接")
                raise ApiError("revoked", "授权已失效，请重新连接", 401)
            if c == "consent_required" and isinstance(extra.get("docs"), dict):   # 要先同意的协议：给出在市场网页上看全文的地址
                base = self._url()
                extra["docs"] = {k: {**v, "url": base + "/#/docs/" + k} for k, v in extra["docs"].items()
                                 if isinstance(k, str) and k.isidentifier() and isinstance(v, dict)}
            if c == "insufficient_scope":            # O4 新加的权限：以前连接的设备没有
                msg = "这台电脑连接市场时没有授权这项功能：在「本机设置 → 连接市场」里解绑后重新连接，授权时勾上它"
            raise ApiError(c, msg, code if 400 <= code < 600 else 502, **extra)
        raise ApiError("revoked", "授权已失效，请重新连接", 401)          # 走不到这里

    def consent(self, agreed) -> dict:
        """扣费前市场要求同意的协议（409 consent_required，带 docs）：用户在本机勾选后，把 {协议: 版本} 交给市场记录。"""
        if not (isinstance(agreed, dict) and agreed and len(agreed) <= 10
                and all(isinstance(k, str) and isinstance(v, str) for k, v in agreed.items())):
            raise ApiError("bad_value", "agreed 要是 {协议: 版本}", 400)
        return self.request("POST", "/market/v1/consent", {"agreed": agreed})

    def fetch(self, path: str, *, auth: bool = True, limit: int = 32 << 20, timeout: float = 60.0) -> tuple[bytes, str]:
        """GET 原始字节（作品图片、插件包）→ (字节, Content-Type)。只取市场地址下的路径；出错抛 ApiError。"""
        if not (isinstance(path, str) and path.startswith(FETCH_PATHS) and ".." not in path and "//" not in path):
            raise ApiError("bad_response", "市场给的下载地址不对", 502)
        for attempt in (0, 1):
            headers = {"Authorization": "Bearer " + self.access_token(force=attempt == 1)} if auth else {}
            try:
                code, raw, ctype = self.http_raw("GET", self._url() + path, headers, timeout, limit)
            except OSError as e:
                raise ApiError("market_unreachable", "连不上市场（" + (getattr(e, "reason", None) and str(e.reason) or type(e).__name__)
                               + "），检查网络和市场地址", 502) from None
            except ValueError as e:
                raise ApiError("too_large", str(e), 502) from None
            if code == 401 and auth and attempt == 0:
                continue
            if code == 200:
                return raw, ctype
            try:
                out = json.loads(raw.decode("utf-8"))
            except ValueError:
                out = {}
            c, msg, extra = _err(out if isinstance(out, dict) else {})
            if code == 401 and auth:
                with self._lock:
                    self._drop("授权已失效，请重新连接")
                raise ApiError("revoked", "授权已失效，请重新连接", 401)
            raise ApiError(c, msg, code if 400 <= code < 600 else 502, **extra)
        raise ApiError("revoked", "授权已失效，请重新连接", 401)          # 走不到这里

    def connected(self) -> bool:
        with self._lock:
            return self._tokens() is not None

    # ------------------------------------------------------------------ 解绑
    def disconnect(self) -> dict:
        with self._lock:
            self._pending = None
            t = self._tokens()
            if not t:
                self._error = None
                return {"ok": True, "cloud_revoked": None}
            cloud = False
            try:
                tok = self.access_token()
                code, _ = self._call("POST", "/device/v1/revoke", {}, tok, timeout=8.0)
                cloud = code == 200
            except ApiError as e:
                cloud = e.code == "revoked"                    # 平台那边本来就失效了
            self._drop(None)
        return {"ok": True, "cloud_revoked": cloud}

    def stop(self) -> None:
        self._stop.set()
