"""插件子进程的审计钩子（D19）：本机插件（runtime: local / trusted）的代码在插件子进程里跑，钩子按清单和用户同意的权限拦。

只在「正在执行插件代码」时生效（running() 里面）；外壳自己的代码（取 K 线、读写插件存储）不受影响，
插件代码调外壳给的能力（ctx.storage、ctx.use……）时外壳用 host() 包起来。

拦什么：
- 联网：只放行清单里声明了、并且用户同意了的 network:<域名>（*.域名 含子域名）。域名解析（socket.getaddrinfo）按域名查；
  连接（socket.connect）只认这些域名解析出来的地址或直接写的允许域名；开监听端口（socket.bind）一律不行；
- 启动别的程序：subprocess、os.system、os.exec*、os.spawn*、os.startfile、os.posix_spawn、os.fork；
- 加载动态库（ctypes）、改注册表；
- 写文件：只能写系统临时目录和这个插件自己的数据目录（数据目录 plugin-data/<发布者>/<插件名>/）；删除、改名、建目录同样；
- 读文件：不能读本机业务库（持仓等在 db/ 里）、config.toml、备份目录；个人数据只能经用户同意的权限由外壳给；
- 直接打开 SQLite（sqlite3.connect）：不行，私有存储用 ctx.storage。

说明：审计钩子是「防误用、防一般的越权」的护栏，不是强隔离——插件代码和股海星图在同一个用户身份下运行，
真正的关口是签名（D20）和安装时的权限同意。没签名的插件只能在开发者模式里装，界面上一直有红条提醒。
"""
from __future__ import annotations

import os
import socket
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

BLOCK = {
    "subprocess.Popen": "启动别的程序", "os.system": "执行系统命令", "os.exec": "启动别的程序", "os.spawn": "启动别的程序",
    "os.posix_spawn": "启动别的程序", "os.startfile": "打开别的程序或文件", "os.fork": "复制进程", "os.forkpty": "复制进程",
    "os.kill": "结束别的进程", "ctypes.dlopen": "加载动态库", "ctypes.dlsym": "调用动态库", "ctypes.call_function": "调用动态库",
    "winreg.CreateKey": "改注册表", "winreg.SetValue": "改注册表", "winreg.DeleteKey": "改注册表", "winreg.DeleteValue": "改注册表",
    "winreg.SaveKey": "改注册表", "winreg.LoadKey": "改注册表", "sqlite3.connect": "直接打开数据库（插件存储请用 ctx.storage）",
    "socket.bind": "开监听端口", "os.chdir": "改当前目录",
}
PATH_EVENTS = {"os.remove": 0, "os.rename": 0, "os.rmdir": 0, "os.mkdir": 0, "shutil.rmtree": 0, "os.chmod": 0,
               "os.truncate": 0, "os.utime": 0, "os.link": 0, "os.symlink": 1, "shutil.copyfile": 1, "shutil.move": 1}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC


class SandboxError(PermissionError):
    pass


@dataclass
class Policy:
    plugin: str
    hosts: list[str] = field(default_factory=list)        # 允许的域名（network: 后面那段，*.x 含子域名）
    write_dirs: list[Path] = field(default_factory=list)
    ips: set = field(default_factory=set)                  # 允许的域名解析出来的地址


_stack: list[Policy] = []
_host = 0
_deny_read: list[Path] = []
_installed = False


def _norm(p) -> Path | None:
    try:
        if isinstance(p, int):
            return None
        if isinstance(p, bytes):
            p = os.fsdecode(p)
        return Path(os.path.abspath(os.fspath(p)))
    except (TypeError, ValueError):
        return None


def _under(p: Path, dirs) -> bool:
    s = os.path.normcase(str(p))
    for d in dirs:
        ds = os.path.normcase(str(d))
        if s == ds or s.startswith(ds.rstrip("\\/") + os.sep):
            return True
    return False


def host_allowed(host: str, hosts: list[str]) -> bool:
    h = str(host or "").lower().rstrip(".")
    for pat in hosts:
        if pat.startswith("*."):
            base = pat[2:]
            if h == base or h.endswith("." + base):
                return True
        elif h == pat:
            return True
    return False


def _deny(pol: Policy, what: str):
    raise SandboxError(f"插件 {pol.plugin} 不能{what}（没有这个权限）")


def _hook(event: str, args) -> None:
    if not _stack or _host:
        return
    pol = _stack[-1]
    if event in BLOCK:
        _deny(pol, BLOCK[event])
    if event == "open":
        path, mode, flags = (list(args) + [None, None, None])[:3]
        p = _norm(path)
        if p is None:
            return
        writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (isinstance(flags, int) and flags & _WRITE_FLAGS)
        if writing and not _under(p, pol.write_dirs):
            _deny(pol, f"写文件 {p}")
        if _under(p, _deny_read):
            _deny(pol, f"读 {p}（本机业务库、配置和备份不给插件直接读）")
    elif event in PATH_EVENTS:
        for a in args[:2] if PATH_EVENTS[event] else args[:1]:
            p = _norm(a)
            if p is not None and not _under(p, pol.write_dirs):
                _deny(pol, f"改动文件 {p}")
    elif event == "socket.getaddrinfo":
        if not host_allowed(args[0], pol.hosts):
            _deny(pol, f"连接 {args[0]}")
    elif event == "socket.connect":
        addr = args[1] if len(args) > 1 else None
        if not isinstance(addr, tuple) or not addr:
            _deny(pol, "用这种方式连接")
        h = str(addr[0])
        if h not in pol.ips and not host_allowed(h, pol.hosts):
            _deny(pol, f"连接 {h}")


_orig_getaddrinfo = socket.getaddrinfo


def _getaddrinfo(host, *a, **kw):
    res = _orig_getaddrinfo(host, *a, **kw)
    if _stack and not _host:                          # 允许的域名解析出来的地址：之后的 connect 认这些
        for r in res:
            try:
                _stack[-1].ips.add(str(r[4][0]))
            except (IndexError, TypeError):
                pass
    return res


def install(deny_read: list[Path]) -> None:
    """在插件子进程里装一次（装上去就卸不掉，所以只在插件子进程里装）。"""
    global _installed
    if _installed:
        return
    _deny_read[:] = [Path(os.path.abspath(p)) for p in deny_read]
    sys.dont_write_bytecode = True                    # 不往插件目录写 __pycache__（包的内容哈希不受影响，也省得被拦）
    socket.getaddrinfo = _getaddrinfo
    sys.addaudithook(_hook)
    _installed = True


@contextmanager
def running(pol: Policy):
    """执行插件代码（入口函数、导入插件模块）。"""
    global _host
    saved, _host = _host, 0
    _stack.append(pol)
    try:
        yield pol
    finally:
        _stack.pop()
        _host = saved


@contextmanager
def host():
    """插件代码调外壳给的能力时，外壳自己的代码不受限制。"""
    global _host
    _host += 1
    try:
        yield
    finally:
        _host -= 1


def policy(plugin: str, hosts: list[str], data_dir: Path) -> Policy:
    tmp = tempfile.gettempdir()
    dirs = {Path(os.path.abspath(tmp)), Path(tmp).resolve(), Path(os.path.abspath(data_dir))}     # 临时目录可能有 8.3 短名
    return Policy(plugin, list(hosts), sorted(dirs))
