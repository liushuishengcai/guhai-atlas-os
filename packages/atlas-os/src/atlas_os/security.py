"""本地网关的安全（方案 5.3）。本机没有登录，靠下面几道门：

1. Host 头只认 localhost / 127.0.0.1 / ::1 / 本机的局域网 IP / 本机名（挡 DNS 重绑定：恶意网站的域名进不来）；
2. 每个 /api/ 请求都要带 X-Atlas-Token：
   - 本机访问：令牌是这次启动随机生成的「本机令牌」，嵌在首页 HTML 里，只有同源页面读得到；
   - 局域网设备：令牌是配对时拿到的「设备令牌」（库里只存 SHA-256），可以在电脑上移除；
   自定义请求头让跨站的表单、图片、脚本请求都带不上，也就做不了跨站写（CSRF）；网关不开 CORS，跨站读不到返回；
3. 局域网访问默认打开（D6），但新设备要配对：
   - 配对码：设备打开配对页 → 申请 → 页面显示 6 位配对码 → 电脑上看到「有设备请求连接」，核对配对码后点允许；
   - 扫码：电脑设置页生成一次性票据（5 分钟、只能用一次），做成二维码，手机扫码直接配对；
   没配对的设备只能访问配对接口和静态文件，拿不到任何数据。
4. 本机令牌只给从 127.0.0.1 / ::1 连进来的请求；局域网连进来的即使猜到也不认（防止抓包后重放）。
本机上别的程序能读首页拿到令牌——同一台电脑上的恶意程序不在这套防护的范围内（它本来就能直接读数据库文件）。
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field

from atlas_core.clock import MarketClock

from .db import Database
from .errors import ApiError

HEADER = "x-atlas-token"
PAIR_TTL = 300                 # 配对申请、扫码票据 5 分钟有效
PAIR_MAX_PENDING = 5           # 同时最多这么多个待确认的申请
LOOPBACK = {"127.0.0.1", "::1"}


def is_local_client(client_ip: str) -> bool:
    """判断客户端是否视作本机（默认仅回环地址；Docker/NAS 可通过 ATLAS_OS_TRUST_LOCAL_NETS 显式配置可信网段）。"""
    if not client_ip:
        return False
    if client_ip in LOOPBACK:
        return True
    raw = os.environ.get("ATLAS_OS_TRUST_LOCAL_NETS", "").strip()
    if not raw:
        return False
    try:
        ip = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    for part in raw.split(","):
        p = part.strip()
        if not p:
            continue
        try:
            if ip in ipaddress.ip_network(p, strict=False):
                return True
        except ValueError:
            continue
    return False


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def local_addresses() -> set[str]:
    """本机的 IP（含回环）。网卡变了（换 WiFi）也能认：每次判断时都会补上当前连接的服务端地址。"""
    out = set(LOOPBACK)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            out.add(info[4][0].split("%")[0])
    except OSError:
        pass
    return out


def host_allowed(host_header: str, server_ip: str | None, port: int) -> bool:
    """Host 头是不是指向本机：localhost、回环、本机 IP、连接实际到达的地址、本机名。端口必须一致（没写端口的拒绝）。"""
    h = (host_header or "").strip().lower()
    if not h:
        return False
    if h.startswith("["):                                     # [::1]:17800
        name, _, rest = h[1:].partition("]")
        p = rest[1:] if rest.startswith(":") else ""
    else:
        name, _, p = h.rpartition(":") if h.count(":") == 1 else (h, "", "")
    extra = os.environ.get("ATLAS_OS_ALLOWED_HOSTS", "").strip()
    if extra:
        allowed = {x.strip().lower() for x in extra.split(",") if x.strip()}
        if "*" in allowed or h in allowed or (p == str(port) and name in allowed):
            return True
    if p != str(port):
        return False
    if name in ("localhost",):
        return True
    hostname = socket.gethostname().lower()
    if name in (hostname, hostname + ".local"):
        return True
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return False                                          # 其他域名一律不认（DNS 重绑定）
    s = str(ip)
    return ip.is_loopback or s == server_ip or s in local_addresses()


@dataclass
class PairRequest:
    id: str                    # 给申请的设备轮询用（相当于它的私密凭证）
    code: str                  # 6 位配对码，两边对照
    ip: str
    ua: str
    name: str
    created: float
    status: str = "pending"    # pending / approved / denied
    token: str | None = None   # 批准后发一次，取走即清空


@dataclass
class Guard:
    db: Database
    clock: MarketClock = field(default_factory=MarketClock)
    local_token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    _pending: dict[str, PairRequest] = field(default_factory=dict)
    _tickets: dict[str, float] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _seen: dict[int, float] = field(default_factory=dict)

    def _now(self) -> str:
        return self.clock.now().isoformat(timespec="seconds")

    # ---------------------------------------------------------------- 令牌核对
    def check(self, token: str | None, client_ip: str) -> str | None:
        """返回请求者身份：'local'、'device:<id>'；不认返回 None。"""
        if not token:
            return None
        if is_local_client(client_ip) and hmac.compare_digest(token, self.local_token):
            return "local"
        with self.db.read() as c:
            r = c.execute("SELECT id FROM paired_devices WHERE token_hash=? AND revoked_at IS NULL", (sha(token),)).fetchone()
        if not r:
            return None
        did = r[0]
        now = time.time()
        if now - self._seen.get(did, 0) > 300:                # 最近使用时间每 5 分钟最多写一次
            self._seen[did] = now
            with self.db.write() as c:
                c.execute("UPDATE paired_devices SET last_seen=?, ip=? WHERE id=?", (self._now(), client_ip, did))
        return f"device:{did}"

    # ---------------------------------------------------------------- 配对码
    def _expire(self) -> None:
        now = time.time()
        for k in [k for k, r in self._pending.items() if now - r.created > PAIR_TTL]:
            del self._pending[k]
        for k in [k for k, t in self._tickets.items() if now - t > PAIR_TTL]:
            del self._tickets[k]

    def request_pair(self, ip: str, ua: str, name: str) -> dict:
        name = (name or "").strip()[:30] or "局域网设备"
        with self._lock:
            self._expire()
            mine = [r for r in self._pending.values() if r.ip == ip and r.status == "pending"]
            for r in mine:                                    # 同一 IP 只留最新的一个申请
                del self._pending[r.id]
            if sum(r.status == "pending" for r in self._pending.values()) >= PAIR_MAX_PENDING:
                raise ApiError("busy", "待确认的配对申请太多了，请先在电脑上处理", 429)
            r = PairRequest(secrets.token_urlsafe(24), f"{secrets.randbelow(10**6):06d}", ip, (ua or "")[:200], name,
                            time.time())
            self._pending[r.id] = r
        return {"request": r.id, "code": r.code, "expires_in": PAIR_TTL}

    def pair_status(self, rid: str) -> dict:
        with self._lock:
            self._expire()
            r = self._pending.get(rid)
            if not r:
                return {"status": "expired"}
            if r.status == "approved" and r.token:
                token, r.token = r.token, None
                del self._pending[rid]
                return {"status": "approved", "token": token}
            if r.status == "denied":
                del self._pending[rid]
            return {"status": r.status}

    def pending(self) -> list[dict]:
        with self._lock:
            self._expire()
            return [{"id": r.id[:8], "code": r.code, "ip": r.ip, "ua": r.ua, "name": r.name,
                     "age_s": int(time.time() - r.created)} for r in self._pending.values() if r.status == "pending"]

    def decide(self, short_id: str, approve: bool) -> dict:
        with self._lock:
            self._expire()
            hit = [r for r in self._pending.values() if r.id[:8] == short_id and r.status == "pending"]
            if len(hit) != 1:
                raise ApiError("not_found", "这个配对申请已经过期或处理过了", 404)
            r = hit[0]
            if not approve:
                r.status = "denied"
                return {"ok": True}
            r.token = self._new_device(r.name, r.ip, r.ua)
            r.status = "approved"
        return {"ok": True}

    # ---------------------------------------------------------------- 扫码
    def new_ticket(self) -> dict:
        with self._lock:
            self._expire()
            t = secrets.token_urlsafe(24)
            self._tickets[t] = time.time()
        return {"ticket": t, "expires_in": PAIR_TTL}

    def use_ticket(self, ticket: str, ip: str, ua: str, name: str) -> dict:
        with self._lock:
            self._expire()
            if not ticket or ticket not in self._tickets:
                raise ApiError("bad_ticket", "二维码已经过期或用过了，请在电脑上重新生成", 403)
            del self._tickets[ticket]
        return {"token": self._new_device((name or "").strip()[:30] or "扫码配对的设备", ip, (ua or "")[:200])}

    # ---------------------------------------------------------------- 已配对设备
    def _new_device(self, name: str, ip: str, ua: str) -> str:
        token = secrets.token_urlsafe(32)
        with self.db.write() as c:
            c.execute("INSERT INTO paired_devices (name, token_hash, ip, ua, created_at) VALUES (?,?,?,?,?)",
                      (name, sha(token), ip, ua, self._now()))
        return token

    def devices(self) -> list[dict]:
        with self.db.read() as c:
            rows = c.execute("""SELECT id, name, ip, ua, created_at, last_seen FROM paired_devices
                                WHERE revoked_at IS NULL ORDER BY id""").fetchall()
        return [dict(r) for r in rows]

    def revoke(self, did) -> None:
        with self.db.write() as c:
            n = c.execute("UPDATE paired_devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                          (self._now(), int(did))).rowcount
        if not n:
            raise ApiError("not_found", "没有这台设备", 404)
