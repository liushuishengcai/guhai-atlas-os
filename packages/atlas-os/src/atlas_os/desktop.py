"""桌面模式（O1 第 5 项，免安装包用）：`atlas-os desktop`，由包里的「股海星图.exe」用 pythonw 启动。

- 本地服务跑在后台线程里，主线程是托盘图标（pystray）：打开股海星图、开机自动启动、打开数据目录、退出；
- 同一个数据目录只跑一份：端口上已经是股海星图在跑，就只打开浏览器然后退出；端口被别的程序占了，弹窗说明；
- 开机自启 = 当前用户注册表 Run 里一项，指向包里的「股海星图.exe --background」（不开浏览器）；
  只在免安装包里能用（开发环境没有启动器，菜单里灰掉）；
- 桌面快捷方式（2026-12-05 产品负责人要的）：免安装包第一次启动时在桌面建「股海星图」快捷方式（数据目录里记一笔，
  用户自己删了就不再建）；换了程序文件夹（升级）、原来的快捷方式指向的启动器已经不在了，就改指向这一份；
  托盘菜单里可以开关；卸载时一起删。测试用的 --no-tray 模式不建；
- 卸载（`atlas-os uninstall`，包里的「卸载.cmd」）：先问要不要连数据一起删，再删开机自启、桌面快捷方式和程序文件夹。
  股海星图正在运行时不卸载（请先在托盘里退出）。

免安装包的根目录：`<根>/python/pythonw.exe`、`<根>/股海星图.exe`、`<根>/web/`、`<根>/portable.json`（标记文件）。
数据不放程序文件夹里（默认 %LOCALAPPDATA%\\GuhaiAtlasOS），换版本 = 换程序文件夹，数据不动。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from atlas_core.clock import MarketClock

from . import __version__, config as config_mod

APP = "guhai-atlas-os"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "GuhaiAtlasOS"
LAUNCHER = "股海星图.exe"
MARKER = "portable.json"
TITLE = "股海星图开源版"


# ---------------------------------------------------------------------- 免安装包
def portable_root(executable: str | None = None) -> Path | None:
    """免安装包的根目录（python/ 的上一级，有标记文件）；开发环境返回 None。"""
    root = Path(executable or sys.executable).resolve().parent.parent
    try:
        info = json.loads((root / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return root if info.get("app") == APP else None


def launcher_path(root: Path | None) -> Path | None:
    p = root / LAUNCHER if root else None
    return p if p and p.exists() else None


# ---------------------------------------------------------------------- 开机自启
def _winreg():
    import winreg
    return winreg


def autostart_get(reg=None) -> str | None:
    """注册表里开机自启那一项的命令行；没有返回 None。"""
    reg = reg or _winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_READ) as k:
            return reg.QueryValueEx(k, RUN_NAME)[0]
    except OSError:
        return None


def autostart_command(exe: Path) -> str:
    return f'"{exe}" --background'


def autostart_set(exe: Path | None, on: bool, reg=None) -> None:
    reg = reg or _winreg()
    with reg.CreateKeyEx(reg.HKEY_CURRENT_USER, RUN_KEY, 0, reg.KEY_SET_VALUE) as k:
        if on:
            if exe is None:
                raise RuntimeError("开发环境没有启动器，不能设开机自启")
            reg.SetValueEx(k, RUN_NAME, 0, reg.REG_SZ, autostart_command(exe))
        else:
            try:
                reg.DeleteValue(k, RUN_NAME)
            except FileNotFoundError:
                pass


def _cmd_exe(cmd: str) -> Path | None:
    if cmd and cmd.startswith('"') and '"' in cmd[1:]:
        return Path(cmd[1:cmd.index('"', 1)])
    return None


def autostart_follow(exe: Path | None, reg=None) -> bool:
    """程序文件夹换了位置（或换了新版本的文件夹）：开机自启原来指向的启动器已经不在了，就改指向这一份。"""
    if exe is None:
        return False
    cur = autostart_get(reg)
    old = _cmd_exe(cur or "")
    if cur and old and old != exe and not old.exists():
        autostart_set(exe, True, reg)
        return True
    return False


# ---------------------------------------------------------------------- 桌面快捷方式
SHORTCUT = "股海星图.lnk"
SHORTCUT_MARK = "desktop-shortcut.json"         # 数据目录里：建过快捷方式（用户删了就不再自动建）
_DESKTOP_GUID = "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"   # FOLDERID_Desktop（桌面被 OneDrive 挪走了也认得）


def desktop_dir() -> Path | None:
    """当前用户的桌面文件夹；不是 Windows 或取不到时返回 None。"""
    if sys.platform != "win32":
        return None
    import ctypes
    import uuid
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    u = uuid.UUID(_DESKTOP_GUID)
    g = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8).from_buffer_copy(u.bytes[8:]))
    buf = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(buf)) != 0:
        return None
    try:
        return Path(buf.value) if buf.value else None
    finally:
        ctypes.windll.ole32.CoTaskMemFree(buf)


def _ps(script: str, timeout: float = 30) -> str:
    """用 PowerShell 跑一小段（建、读 .lnk 用 WScript.Shell；内嵌的 Python 没有 pywin32）。输出按 UTF-8 读。"""
    import base64
    enc = base64.b64encode(("[Console]::OutputEncoding=[Text.Encoding]::UTF8;" + script).encode("utf-16-le")).decode()
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
                       capture_output=True, timeout=timeout, creationflags=0x08000000 if sys.platform == "win32" else 0)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or b"").decode("utf-8", "replace").strip()[:300] or f"PowerShell 退出码 {r.returncode}")
    return (r.stdout or b"").decode("utf-8", "replace")


def _psq(v) -> str:
    return "'" + str(v).replace("'", "''") + "'"


def shortcut_target(lnk: Path) -> Path | None:
    """快捷方式指向的程序；没有这个快捷方式返回 None。"""
    if not lnk.exists():
        return None
    out = _ps(f"(New-Object -ComObject WScript.Shell).CreateShortcut({_psq(lnk)}).TargetPath").strip()
    return Path(out) if out else None


def shortcut_make(lnk: Path, exe: Path) -> None:
    _ps(f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut({_psq(lnk)}); $s.TargetPath={_psq(exe)}; "
        f"$s.WorkingDirectory={_psq(exe.parent)}; $s.IconLocation={_psq(str(exe) + ',0')}; $s.Description={_psq(TITLE)}; $s.Save()")


def _same(a: Path | None, b: Path | None) -> bool:
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _mark(home: Path, lnk: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / SHORTCUT_MARK).write_bytes(json.dumps({"shortcut": str(lnk), "at": MarketClock().now().isoformat(timespec="seconds")},
                                                  ensure_ascii=False).encode("utf-8"))


def shortcut_follow(exe: Path | None, home: Path, desk: Path | None = None, make=None, target=None) -> str:
    """启动时调：created 第一次建了；moved 原来的指向的启动器没了、改指向这一份；kept 已经有；skipped 不建
    （开发环境、找不到桌面、建过又被用户删了）。make、target 测试时换成假的。"""
    make, target = make or shortcut_make, target or shortcut_target
    if exe is None:
        return "skipped"
    desk = desk or desktop_dir()
    if desk is None or not desk.is_dir():
        return "skipped"
    lnk = desk / SHORTCUT
    if lnk.exists():
        old = target(lnk)
        if old and not _same(old, exe) and not old.exists():
            make(lnk, exe)
            _mark(home, lnk)
            return "moved"
        if not (home / SHORTCUT_MARK).exists():
            _mark(home, lnk)
        return "kept"
    if (home / SHORTCUT_MARK).exists():
        return "skipped"
    make(lnk, exe)
    _mark(home, lnk)
    return "created"


def shortcut_remove(root: Path, desk: Path | None = None, target=None) -> bool:
    """卸载时：桌面上指向这个程序文件夹的快捷方式删掉（指向别处的不动）。"""
    target = target or shortcut_target
    desk = desk or desktop_dir()
    lnk = desk / SHORTCUT if desk else None
    if not lnk or not lnk.exists():
        return False
    t = target(lnk)
    if t and (_same(t.parent, root) or any(_same(x, root) for x in t.parents)):
        lnk.unlink()
        return True
    return False


# ---------------------------------------------------------------------- 单实例
def ping(port: int, timeout: float = 1.5) -> dict | None:
    """端口上是不是股海星图开源版：是就返回 /api/v1/ping 的结果。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/v1/ping", timeout=timeout) as r:
            out = json.loads(r.read())
            return out if out.get("app") == APP else None
    except (OSError, ValueError):
        return None


def port_busy(port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def message(text: str, title: str = TITLE, kind: int = 0x40) -> int:
    """弹窗（pythonw 没有控制台，错误只能这样告诉用户）。kind：0x40 信息、0x10 错误、0x23 是/否/取消（问号）。"""
    if sys.platform != "win32":
        print(text)
        return 0
    import ctypes
    return ctypes.windll.user32.MessageBoxW(None, text, title, kind | 0x10000)   # MB_SETFOREGROUND


def _log_to_file(cfg) -> None:
    """pythonw 没有标准输出：都写进 logs/desktop.log。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    cfg.logs_dir.mkdir(parents=True, exist_ok=True)
    f = open(cfg.logs_dir / "desktop.log", "a", encoding="utf-8", buffering=1)   # noqa: SIM115
    sys.stdout = sys.stderr = f


# ---------------------------------------------------------------------- 运行
class Desktop:
    def __init__(self, cfg, state, web_url: str):
        self.cfg, self.state, self.url = cfg, state, web_url
        self.server = None
        self.thread: threading.Thread | None = None
        self.root = portable_root()
        self.exe = launcher_path(self.root)

    def start_server(self, wait: float = 20.0) -> bool:
        import uvicorn

        from .gateway import create_app
        host = "0.0.0.0" if self.state.lan_now else "127.0.0.1"
        conf = uvicorn.Config(create_app(self.state), host=host, port=self.state.port, log_level="warning",
                              access_log=False, proxy_headers=False, server_header=False)
        self.server = uvicorn.Server(conf)
        self.thread = threading.Thread(target=self.server.run, name="atlas-server", daemon=True)
        self.state.start_background()
        self.thread.start()
        t = time.monotonic() + wait
        while time.monotonic() < t:
            if self.server.started:
                return True
            if not self.thread.is_alive():
                return False
            time.sleep(0.1)
        return False

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(10)
        self.state.stop_background()

    def open(self, *_):
        webbrowser.open(self.url)

    def open_home(self, *_):
        os.startfile(self.cfg.home) if sys.platform == "win32" else webbrowser.open(self.cfg.home.as_uri())   # noqa: S606

    def autostart_on(self, *_) -> bool:
        return self.exe is not None and _cmd_exe(autostart_get() or "") == self.exe

    def toggle_autostart(self, *_):
        try:
            autostart_set(self.exe, not self.autostart_on())
        except Exception as e:  # noqa: BLE001
            message(f"设置开机自动启动失败：{e}", kind=0x10)

    def shortcut_on(self, *_) -> bool:
        desk = desktop_dir()
        return bool(desk and (desk / SHORTCUT).exists())

    def toggle_shortcut(self, *_):
        try:
            desk = desktop_dir()
            if desk is None or self.exe is None:
                raise RuntimeError("找不到桌面文件夹")
            lnk = desk / SHORTCUT
            if lnk.exists():
                lnk.unlink()
            else:
                shortcut_make(lnk, self.exe)
            _mark(self.cfg.home, lnk)
        except Exception as e:  # noqa: BLE001
            message(f"设置桌面快捷方式失败：{e}", kind=0x10)

    def follow_shortcut(self) -> None:
        """启动后在后台建 / 改桌面快捷方式（PowerShell 要一两秒，不耽误打开浏览器）；失败只记日志。"""
        try:
            r = shortcut_follow(self.exe, self.cfg.home)
            if r in ("created", "moved"):
                print(f"{MarketClock().now():%Y-%m-%d %H:%M:%S} 桌面快捷方式：{'已建' if r == 'created' else '已改指向这一份'}")
        except Exception as e:  # noqa: BLE001
            print(f"{MarketClock().now():%Y-%m-%d %H:%M:%S} 桌面快捷方式没建成：{e}")

    def menu(self):
        import pystray
        M = pystray.MenuItem
        return pystray.Menu(
            M("打开股海星图", self.open, default=True),
            M("开机自动启动", self.toggle_autostart, checked=self.autostart_on, enabled=self.exe is not None),
            M("桌面快捷方式", self.toggle_shortcut, checked=self.shortcut_on, enabled=self.exe is not None),
            M("打开数据目录", self.open_home),
            pystray.Menu.SEPARATOR,
            M("退出", self.quit),
        )

    def quit(self, icon, *_):
        icon.visible = False
        icon.stop()

    def run_tray(self) -> None:
        import pystray
        from PIL import Image
        img = Image.open(Path(__file__).parent / "static" / "icon-64.png")
        icon = pystray.Icon(RUN_NAME, img, f"{TITLE} {__version__}（http://127.0.0.1:{self.state.port}/）", self.menu())
        icon.run()


def cmd_desktop(a) -> int:
    from .cli import _web_dist
    from .gateway import State

    cfg = config_mod.load()
    _log_to_file(cfg)
    if not cfg.data.tdx_root:
        cfg.data.tdx_root = config_mod.guess_tdx_root()
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    port = a.port or cfg.server.port
    url = f"http://127.0.0.1:{port}/"
    if ping(port):                                   # 已经在跑：打开浏览器就行
        if not a.background:
            webbrowser.open(url)
        return 0
    if port_busy(port):
        message(f"端口 {port} 被别的程序占用了，股海星图开源版启动不了。\n\n"
                f"可以关掉占用它的程序，或者在 {cfg.home / 'config.toml'} 里把 [server] port 改成别的端口。", kind=0x10)
        return 1
    state = State(cfg, web_dist=_web_dist(), port=port, no_lan=a.no_lan)
    d = Desktop(cfg, state, url)
    if sys.platform == "win32":
        autostart_follow(d.exe)
    print(f"{MarketClock().now():%Y-%m-%d %H:%M:%S} 启动 v{__version__}，端口 {port}，数据目录 {cfg.home}")
    if not d.start_server():
        d.stop()
        message(f"股海星图开源版没能启动，详情见 {cfg.logs_dir / 'desktop.log'}", kind=0x10)
        return 1
    if not a.background:
        d.open()
    if not a.no_tray and d.exe is not None:          # 测试用的 --no-tray 不建快捷方式
        threading.Thread(target=d.follow_shortcut, name="desktop-shortcut", daemon=True).start()
    try:
        if a.no_tray:                                # 测试用：没有托盘，等服务自己结束
            while d.thread.is_alive():
                d.thread.join(1)
        else:
            d.run_tray()
    finally:
        d.stop()
    return 0


# ---------------------------------------------------------------------- 卸载
def _is_link(p: Path) -> bool:
    return p.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(p))


def uninstall_plan(root: Path | None, home: Path) -> dict:
    """检查能不能卸载，返回要做的事；不能卸载的抛 RuntimeError（原因写清楚）。"""
    if root is None:
        raise RuntimeError("这不是免安装包（找不到 portable.json），开发环境不用卸载。")
    if root.parent == root or len(root.parts) < 2:
        raise RuntimeError(f"程序文件夹 {root} 不对，不卸载。")
    if _is_link(root):
        raise RuntimeError(f"程序文件夹 {root} 是链接，不卸载。")
    data_ok = home.is_dir() and not _is_link(home) and (
        (home / "config.toml").exists() or (home / "db" / "local.sqlite3").exists())
    if home.resolve() == root.resolve() or root.resolve() in home.resolve().parents:
        raise RuntimeError("数据目录在程序文件夹里面，请先把数据目录挪出来再卸载。")
    return {"root": root, "home": home, "home_ok": data_ok}


def cmd_uninstall(a) -> int:
    cfg = config_mod.load()
    try:
        plan = uninstall_plan(portable_root(), cfg.home)
    except RuntimeError as e:
        message(str(e), kind=0x10)
        return 1
    if ping(cfg.server.port):
        message("股海星图开源版正在运行。请先在右下角托盘图标上点「退出」，再卸载。", kind=0x10)
        return 1
    root, home = plan["root"], plan["home"]
    data_line = (f"数据目录：{home}\n（持仓、台账、观察池、笔记、设置、备份和 K 线库）" if plan["home_ok"]
                 else "没找到数据目录。")
    ans = message(f"要卸载股海星图开源版吗？\n\n程序文件夹：{root}\n{data_line}\n\n"
                  "是：卸载，同时删除数据\n否：卸载，保留数据（以后重新解压就能接着用）\n取消：不卸载", kind=0x23)
    if ans not in (6, 7):                            # 6 是、7 否、2 取消
        return 0
    if ans == 6 and plan["home_ok"]:
        if message(f"确定删除数据目录？删除后持仓、台账等数据找不回来。\n\n{home}\n\n"
                   f"如果想留一份，先点「取消」，到设置页「备份与迁移」下载一份备份。", kind=0x31) != 1:   # 确定/取消
            return 0
    if sys.platform == "win32":
        cmd = autostart_get()
        if cmd and _cmd_exe(cmd) and _cmd_exe(cmd).parent == root:
            autostart_set(None, False)
        try:
            shortcut_remove(root)
        except Exception:  # noqa: BLE001  删不掉快捷方式不影响卸载
            pass
    if ans == 6 and plan["home_ok"]:
        shutil.rmtree(home, ignore_errors=True)
    # 程序文件夹等这个进程退出后再删（自己正在用里面的 python）
    tmp = os.environ.get("TEMP") or str(Path.home())
    subprocess.Popen(["cmd", "/c", f'ping -n 3 127.0.0.1 >nul & rmdir /s /q "{root}"'], cwd=tmp,
                     creationflags=0x08000000 | 0x00000008, close_fds=True)   # CREATE_NO_WINDOW | DETACHED_PROCESS
    message("股海星图开源版已卸载。" + ("" if ans == 6 else f"\n\n数据保留在 {home}"))
    return 0
