import os
import socket
import subprocess
import tempfile


def hello(ctx):
    return {"n": ctx.params["n"], "items": list(range(ctx.params["n"])), "has_market": ctx.market is not None}


def mine(ctx):
    k = ctx.storage.get("count", 0) + 1
    ctx.storage.put("count", k)
    return {"count": k, "user": ctx.user_id}


def market(ctx):
    syms = ctx.market.symbols()
    d = ctx.market.raw_daily(syms[0])
    return {"symbols": len(syms), "days": len(ctx.market.trading_days()), "first": syms[0], "bars": len(d["d"]),
            "names": len(ctx.market.names())}


def probe(ctx):
    """试一样被禁止（或允许）的事：成功返回 ok，被拦就让异常抛出去。"""
    what = ctx.params["what"]
    if what == "net":                       # 没声明的域名
        socket.getaddrinfo("example.org", 80)
    elif what == "net_ip":                  # 直接连 IP
        s = socket.socket()
        s.settimeout(0.5)
        try:
            s.connect(("127.0.0.1", 9))
        finally:
            s.close()
    elif what == "proc":
        subprocess.run(["cmd", "/c", "echo", "x"] if os.name == "nt" else ["echo", "x"])
    elif what == "system":
        os.system("echo x")
    elif what == "write":                   # 写到插件自己的目录外（这里写到当前目录）
        with open(os.path.abspath("evil.txt"), "w") as f:
            f.write("x")
    elif what == "write_tmp":               # 临时目录可以写
        with tempfile.NamedTemporaryFile("w", delete=True) as f:
            f.write("ok")
    elif what == "read":                    # 读给定的文件（本机业务库应该被拦）
        with open(ctx.params["path"], "rb") as f:
            f.read(16)
    elif what == "sqlite":
        import sqlite3
        sqlite3.connect(":memory:")
    elif what == "ctypes":
        import ctypes
        ctypes.CDLL("kernel32" if os.name == "nt" else None)
    return {"ok": what}
