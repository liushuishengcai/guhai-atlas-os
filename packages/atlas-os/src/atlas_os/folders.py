"""选通达信目录用（首次启动向导、「本机设置 → K 线数据」；只限本机）。

浏览器拿不到本机文件夹的完整路径，所以由本机网关列目录，页面里一层层点进去选：
- list_dir(path)：列一个目录下的子目录（隐藏、系统目录不列），标出哪些是通达信目录（有 vipdoc/sh/lday）；
  path 为空列出各个盘（Windows）或根目录。
- find_tdx()：自动查找本机的通达信目录：先看常见位置（config.TDX_GUESSES）和注册表里的安装记录，
  再把各个本地硬盘往下扫几层（跳过系统、临时目录，限时、限目录数）；扫硬盘时只认像装好的通达信的目录
  （有 vipdoc，还有 T0002 或 TdxW.exe），单拷了一份 vipdoc 的、测试用的假目录不算；只读，不改任何文件。
"""
from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

from .config import TDX_GUESSES

MAX_LIST = 1000                 # 一个目录最多列多少个子目录
SCAN_DEPTH = 4                  # 从盘符往下扫几层（D:\a\b\c\d）
SCAN_DIRS = 60000               # 最多看多少个目录
SCAN_SECONDS = 20.0             # 最多扫多久
SKIP = {"windows", "$recycle.bin", "system volume information", "recovery", "perflogs", "programdata", "msocache",
        "appdata", "node_modules", ".git", "__pycache__", "site-packages", "winsxs", "config.msi", "windowsapps",
        "intel", "amd", "nvidia", "drivers", "documents and settings", "vipdoc", "t0002",
        "tmp", "temp", "cache", ".cache", "$windows.~bt", "$windows.~ws"}
MAX_FOUND = 20                  # 最多列多少个
INSTALLED = ("t0002", "tdxw.exe")   # 装好的通达信目录里有其一
TDX_WORDS = ("通达信", "tdx")     # 注册表里认通达信的关键字（显示名、发布者）


def is_tdx(p: Path) -> bool:
    try:
        return (p / "vipdoc" / "sh" / "lday").is_dir()
    except OSError:
        return False


def _hidden(entry: os.DirEntry) -> bool:
    if entry.name.startswith((".", "$")):
        return True
    attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    return bool(attrs & 0x2 or attrs & 0x4)          # FILE_ATTRIBUTE_HIDDEN、FILE_ATTRIBUTE_SYSTEM


def _link(entry: os.DirEntry) -> bool:
    """符号链接、目录联接不往里走（避免绕圈、扫到别的盘）。"""
    try:
        return entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction())
    except OSError:
        return True


def drives(kinds: tuple[int, ...] = (2, 3, 4)) -> list[str]:
    """Windows 的盘符（2 可移动、3 本地硬盘、4 网络盘）；别的系统返回 ["/"]。"""
    if sys.platform != "win32":
        return ["/"]
    import ctypes
    k32 = ctypes.windll.kernel32
    mask = k32.GetLogicalDrives()
    out = []
    for i in range(26):
        if mask >> i & 1:
            d = f"{chr(65 + i)}:\\"
            if k32.GetDriveTypeW(d) in kinds:
                out.append(d)
    return out


def _norm(path: str) -> Path:
    s = str(path or "").strip().strip('"')
    if re.fullmatch(r"[A-Za-z]:", s):
        s += "\\"
    p = Path(s)
    if not p.is_absolute():
        raise ValueError("要完整路径（例如 D:\\new_tdx）")
    return p


def list_dir(path: str = "") -> dict:
    """{path, parent, tdx, dirs: [{name, path, tdx}], more}；path 为空时 dirs 是各个盘。"""
    if not str(path or "").strip():
        return {"path": "", "parent": None, "tdx": False, "more": False,
                "dirs": [{"name": d, "path": d, "tdx": is_tdx(Path(d)), "drive": True} for d in drives()]}
    p = _norm(path)
    if not p.is_dir():
        raise FileNotFoundError(f"没有这个文件夹：{p}")
    dirs = []
    more = False
    with os.scandir(p) as it:
        for e in it:
            try:
                if not e.is_dir(follow_symlinks=True) or _hidden(e):
                    continue
            except OSError:
                continue
            if len(dirs) >= MAX_LIST:
                more = True
                break
            dirs.append(e.name)
    dirs.sort(key=str.lower)
    parent = p.parent
    return {"path": str(p), "parent": "" if parent == p else str(parent), "tdx": is_tdx(p), "more": more,
            "dirs": [{"name": n, "path": str(p / n), "tdx": is_tdx(p / n)} for n in dirs]}


def _registry() -> list[str]:
    """注册表卸载信息里通达信的安装目录（InstallLocation，没有就取图标、卸载程序所在的目录）。"""
    if sys.platform != "win32":
        return []
    import winreg
    keys = ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"))
    out: list[str] = []
    for hive, sub in keys:
        try:
            root = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        with root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, i)) as k:
                        def val(n):
                            try:
                                return str(winreg.QueryValueEx(k, n)[0] or "")
                            except OSError:
                                return ""
                        who = (val("DisplayName") + " " + val("Publisher")).lower()
                        if not any(w in who for w in TDX_WORDS):
                            continue
                        for n in ("InstallLocation", "DisplayIcon", "UninstallString"):
                            v = val(n).split(",")[0].strip().strip('"')
                            if not v:
                                continue
                            p = Path(v)
                            out.append(str(p if n == "InstallLocation" else p.parent))
                except OSError:
                    continue
    return out


def find_tdx(seconds: float = SCAN_SECONDS, depth: int = SCAN_DEPTH, max_dirs: int = SCAN_DIRS,
             roots: list[str] | None = None, quick: list[str] | None = None) -> dict:
    """{found: [{root, how}], scanned, complete}；how 是 guess（常见位置）、registry（安装记录）、scan（扫硬盘找到的）。"""
    found: list[dict] = []
    seen: set[str] = set()

    def add(p: Path, how: str):
        k = os.path.normcase(str(p))
        if k not in seen and is_tdx(p):
            seen.add(k)
            found.append({"root": str(p), "how": how})

    for g in (TDX_GUESSES if quick is None else quick):
        add(Path(g), "guess")
    for g in (_registry() if quick is None else []):
        add(Path(g), "registry")
    t0 = time.monotonic()
    scanned = 0
    complete = True
    level = [Path(d) for d in (drives((3,)) if roots is None else roots)]
    for _ in range(depth + 1):
        nxt: list[Path] = []
        for d in level:
            if scanned >= max_dirs or time.monotonic() - t0 > seconds:
                complete = False
                break
            scanned += 1
            try:
                with os.scandir(d) as it:
                    entries = list(it)
            except OSError:
                continue
            names = {e.name.lower() for e in entries}
            if "vipdoc" in names:
                if any(n in names for n in INSTALLED):
                    add(d, "scan")
                    if len(found) >= MAX_FOUND:
                        complete = False
                        break
                continue                                  # 有 vipdoc 的目录里面不再往下找
            for e in entries:
                try:
                    if e.name.lower() in SKIP or _link(e) or not e.is_dir(follow_symlinks=False) or _hidden(e):
                        continue
                except OSError:
                    continue
                nxt.append(Path(e.path))
        if not complete:
            break
        level = nxt
    return {"found": found, "scanned": scanned, "complete": complete, "seconds": round(time.monotonic() - t0, 1)}
