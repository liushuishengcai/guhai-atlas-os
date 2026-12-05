"""桌面模式（免安装包）：开机自启、认免安装包、单实例、卸载前检查。全用假注册表，不碰这台电脑的注册表。"""
import json
import sys
from contextlib import contextmanager

import pytest

from atlas_os import desktop
from atlas_os.gateway import State


class FakeReg:
    HKEY_CURRENT_USER, KEY_READ, KEY_SET_VALUE, REG_SZ = "HKCU", 1, 2, 1

    def __init__(self):
        self.data: dict[str, dict] = {}

    @contextmanager
    def _key(self, root, path):
        yield self.data.setdefault(f"{root}\\{path}", {})

    def OpenKey(self, root, path, res=0, access=0):
        if f"{root}\\{path}" not in self.data:
            raise FileNotFoundError(path)
        return self._key(root, path)

    def CreateKeyEx(self, root, path, res=0, access=0):
        return self._key(root, path)

    def QueryValueEx(self, k, name):
        if name not in k:
            raise FileNotFoundError(name)
        return k[name], self.REG_SZ

    def SetValueEx(self, k, name, res, typ, value):
        k[name] = value

    def DeleteValue(self, k, name):
        if name not in k:
            raise FileNotFoundError(name)
        del k[name]


def make_portable(tmp_path, name="pkg"):
    root = tmp_path / name
    (root / "python").mkdir(parents=True)
    (root / "portable.json").write_text(json.dumps({"app": "guhai-atlas-os", "version": "0.1.0"}), encoding="utf-8")
    (root / desktop.LAUNCHER).write_bytes(b"MZ")
    return root


def test_portable_root(tmp_path):
    root = make_portable(tmp_path)
    assert desktop.portable_root(str(root / "python" / "pythonw.exe")) == root.resolve()
    assert desktop.launcher_path(root) == root / desktop.LAUNCHER
    other = tmp_path / "dev" / ".venv" / "Scripts"
    other.mkdir(parents=True)
    assert desktop.portable_root(str(other / "python.exe")) is None            # 开发环境
    (root / "portable.json").write_text('{"app": "x"}', encoding="utf-8")
    assert desktop.portable_root(str(root / "python" / "pythonw.exe")) is None


def test_autostart(tmp_path):
    reg = FakeReg()
    exe = make_portable(tmp_path) / desktop.LAUNCHER
    assert desktop.autostart_get(reg) is None
    desktop.autostart_set(exe, True, reg)
    assert desktop.autostart_get(reg) == f'"{exe}" --background'
    assert desktop._cmd_exe(desktop.autostart_get(reg)) == exe
    desktop.autostart_set(exe, False, reg)
    assert desktop.autostart_get(reg) is None
    desktop.autostart_set(exe, False, reg)                                      # 本来就没有：不报错
    with pytest.raises(RuntimeError):
        desktop.autostart_set(None, True, reg)


def test_autostart_follows_moved_folder(tmp_path):
    reg = FakeReg()
    old = make_portable(tmp_path, "old") / desktop.LAUNCHER
    new = make_portable(tmp_path, "new") / desktop.LAUNCHER
    assert desktop.autostart_follow(new, reg) is False                         # 没开自启：不动
    desktop.autostart_set(old, True, reg)
    assert desktop.autostart_follow(new, reg) is False                         # 旧的还在：不抢
    old.unlink()
    assert desktop.autostart_follow(new, reg) is True                          # 旧的没了：改指向新的
    assert desktop._cmd_exe(desktop.autostart_get(reg)) == new


def test_uninstall_plan(tmp_path):
    root = make_portable(tmp_path)
    home = tmp_path / "home"
    (home / "db").mkdir(parents=True)
    (home / "db" / "local.sqlite3").write_bytes(b"")
    p = desktop.uninstall_plan(root, home)
    assert p["root"] == root and p["home_ok"]
    assert desktop.uninstall_plan(root, tmp_path / "nope")["home_ok"] is False   # 没数据目录：只删程序
    with pytest.raises(RuntimeError, match="不是免安装包"):
        desktop.uninstall_plan(None, home)
    inside = root / "data"
    (inside / "db").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="程序文件夹里面"):
        desktop.uninstall_plan(root, inside)
    with pytest.raises(RuntimeError, match="不对"):
        desktop.uninstall_plan(type(root)(root.anchor), home)


def test_ping_and_single_instance(cfg):
    st = State(cfg, port=17899)
    d = desktop.Desktop(cfg, st, "http://127.0.0.1:17899/")
    assert desktop.ping(17899, 0.3) is None
    assert d.start_server()
    try:
        assert desktop.ping(17899)["app"] == "guhai-atlas-os"
        assert desktop.port_busy(17899)
    finally:
        d.stop()
    assert not d.thread.is_alive()
    assert desktop.ping(17899, 0.3) is None


@pytest.mark.skipif(sys.platform != "win32", reason="托盘只在 Windows 上用")
def test_tray_menu(cfg):
    import pystray
    d = desktop.Desktop(cfg, State(cfg), "http://127.0.0.1:17800/")
    m = d.menu()
    texts = [i.text for i in m.items if i is not pystray.Menu.SEPARATOR]
    assert texts == ["打开股海星图", "开机自动启动", "桌面快捷方式", "打开数据目录", "退出"]
    assert m.items[1].enabled is (d.exe is not None)                           # 开发环境没有启动器：灰掉
    assert m.items[2].enabled is (d.exe is not None)


def test_shortcut_follow(tmp_path):
    """桌面快捷方式：第一次建；用户删了不再建；升级换了文件夹（旧的启动器没了）改指向新的。假的建 / 读，不碰真桌面。"""
    links: dict = {}

    def make(lnk, exe):
        lnk.write_bytes(b"lnk")
        links[str(lnk)] = exe

    def target(lnk):
        return links.get(str(lnk)) if lnk.exists() else None

    desk, home = tmp_path / "桌面", tmp_path / "home"
    desk.mkdir()
    old = make_portable(tmp_path, "old") / desktop.LAUNCHER
    new = make_portable(tmp_path, "new") / desktop.LAUNCHER
    f = lambda exe: desktop.shortcut_follow(exe, home, desk, make, target)   # noqa: E731
    assert f(None) == "skipped"                                                  # 开发环境没有启动器
    assert f(old) == "created" and links[str(desk / desktop.SHORTCUT)] == old
    assert (home / desktop.SHORTCUT_MARK).exists()
    assert f(old) == "kept"
    assert f(new) == "kept" and links[str(desk / desktop.SHORTCUT)] == old       # 旧版本还在：不抢
    old.unlink()
    assert f(new) == "moved" and links[str(desk / desktop.SHORTCUT)] == new      # 旧文件夹删了：改指向新的
    (desk / desktop.SHORTCUT).unlink()
    assert f(new) == "skipped" and not (desk / desktop.SHORTCUT).exists()        # 用户自己删了：不再建
    assert desktop.shortcut_follow(new, home, tmp_path / "没有", make, target) == "skipped"
    make(desk / desktop.SHORTCUT, new)
    assert desktop.shortcut_remove(tmp_path / "old", desk, target) is False      # 指向别的文件夹：不删
    assert desktop.shortcut_remove(new.parent, desk, target) is True and not (desk / desktop.SHORTCUT).exists()


@pytest.mark.skipif(sys.platform != "win32", reason="快捷方式只在 Windows 上用")
def test_shortcut_real_lnk(tmp_path):
    """真建一个 .lnk（在临时目录里，不是真桌面），读回来指向对、中文路径没问题。"""
    exe = make_portable(tmp_path, "股海 星图's") / desktop.LAUNCHER
    desk = tmp_path / "桌面"
    desk.mkdir()
    assert desktop.shortcut_follow(exe, tmp_path / "home", desk) == "created"
    lnk = desk / desktop.SHORTCUT
    assert lnk.exists() and desktop.shortcut_target(lnk) == exe
    assert desktop.shortcut_remove(exe.parent, desk) is True and not lnk.exists()
    assert desktop.desktop_dir() is not None
