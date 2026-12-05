"""选通达信目录：列本机目录、自动查找（atlas_os/folders.py）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from atlas_os import folders


def tdx(p: Path, installed: bool = True) -> Path:
    (p / "vipdoc" / "sh" / "lday").mkdir(parents=True)
    if installed:
        (p / "T0002").mkdir()
    return p


def test_list_dir(tmp_path):
    tdx(tmp_path / "new_tdx")
    (tmp_path / "B 文件夹").mkdir()
    (tmp_path / "a").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "x.txt").write_bytes(b"x")
    d = folders.list_dir(str(tmp_path))
    assert d["path"] == str(tmp_path) and d["parent"] == str(tmp_path.parent) and d["tdx"] is False
    assert [x["name"] for x in d["dirs"]] == ["a", "B 文件夹", "new_tdx"]          # 只列文件夹、不列隐藏的，按名字排
    assert [x["tdx"] for x in d["dirs"]] == [False, False, True]
    assert folders.list_dir(str(tmp_path / "new_tdx"))["tdx"] is True
    with pytest.raises(ValueError):
        folders.list_dir("new_tdx")                                                  # 要完整路径
    with pytest.raises(FileNotFoundError):
        folders.list_dir(str(tmp_path / "没有"))
    top = folders.list_dir("")
    assert top["parent"] is None and top["dirs"] and all(x["path"] for x in top["dirs"])


@pytest.mark.skipif(sys.platform != "win32", reason="盘符只有 Windows 有")
def test_list_drive_root():
    d = folders.list_dir(Path.cwd().anchor[:2])                                   # 「D:」补成「D:\」
    assert d["path"].endswith(":\\") and d["parent"] == ""                          # 盘符的上一级是「此电脑」


def test_find_tdx(tmp_path):
    tdx(tmp_path / "软件" / "new_tdx")                                              # 装好的：有 T0002
    tdx(tmp_path / "备份" / "只有日线", installed=False)                             # 单拷了一份 vipdoc：扫硬盘时不算
    tdx(tmp_path / "tmp" / "new_tdx2")                                              # 临时目录不扫
    tdx(tmp_path / "a" / "b" / "c" / "d" / "e" / "太深")                             # 超过 4 层不扫
    quick = tdx(tmp_path / "常见" / "zd_zsone", installed=False)                      # 常见位置的不要求 T0002
    r = folders.find_tdx(roots=[str(tmp_path)], quick=[str(quick), str(tmp_path / "没有")])
    assert r["complete"] and [(Path(f["root"]).name, f["how"]) for f in r["found"]] == [("zd_zsone", "guess"), ("new_tdx", "scan")]
    r = folders.find_tdx(roots=[str(tmp_path)], quick=[], max_dirs=2)
    assert r["complete"] is False and r["scanned"] == 2                             # 限了目录数：没找完
