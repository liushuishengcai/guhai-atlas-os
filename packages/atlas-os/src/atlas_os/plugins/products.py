"""插件定时任务的产出（清单 job 的产出目录、别的扩展点 products 声明了就能读）。

目录同平台 compute/jobs.py 的做法，放在插件自己的数据目录里（审计钩子允许插件写的地方）：
    plugin-data/<发布者>/<插件名>/work/            插件自己的工作目录（缓存、推进器存档）
    plugin-data/<发布者>/<插件名>/staging/<时间>/  这次的产出先写这里
    plugin-data/<发布者>/<插件名>/product/<时间>/  任务成功后整体改名过来，product/CURRENT 指向它（原子替换），只留最近 2 份；
                                                  产出是按插件的（不分任务）：这一轮什么都没写（例如只发提醒的任务）就不换，
                                                  免得把别的任务的产出换成空的
    plugin-data/<发布者>/<插件名>/runs/            每次运行的摘要（最近 14 天）
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

KEEP_PRODUCTS = 2
RUNS_KEEP_DAYS = 14


def data_dir(home: Path, pid: str) -> Path:
    pub, name = pid.split("/", 1)
    return Path(home) / "plugin-data" / pub / name


def current(home: Path, pid: str) -> tuple[Path, str] | None:
    """插件当前的产出目录和版本（时间戳）；没有返回 None。"""
    base = data_dir(home, pid) / "product"
    try:
        ver = (base / "CURRENT").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    d = base / ver
    return (d, ver) if ver and d.is_dir() else None


def product_dirs(home: Path, pids) -> dict:
    """{插件 id: 当前产出目录}（只给有产出的）。"""
    out = {}
    for pid in pids or ():
        cur = current(home, pid)
        if cur is not None:
            out[pid] = cur[0]
    return out


def product_versions(home: Path, pids) -> dict:
    """{插件 id: 产出版本}：结果缓存键要带上（产出换了，依赖它的结果要重算）。"""
    out = {}
    for pid in pids or ():
        cur = current(home, pid)
        out[pid] = cur[1] if cur else "-"
    return out


def publish(home: Path, pid: str, staging: Path, stamp: str) -> None:
    """把这次的产出换成当前产出（原子替换 CURRENT），只留最近 KEEP_PRODUCTS 份。"""
    base = data_dir(home, pid) / "product"
    base.mkdir(parents=True, exist_ok=True)
    dest = base / stamp
    for i in range(10):                    # Windows 上新建的目录可能被杀毒软件扫描、短暂占用：等一下再试
        try:
            os.replace(staging, dest)
            break
        except PermissionError:
            if i == 9:
                raise
            time.sleep(0.3 * (i + 1))
    tmp = base / "CURRENT.tmp"
    tmp.write_text(stamp, encoding="utf-8")
    os.replace(tmp, base / "CURRENT")
    olds = sorted(p for p in base.iterdir() if p.is_dir() and p.name != stamp)
    for p in olds[:-max(0, KEEP_PRODUCTS - 1)] if KEEP_PRODUCTS > 1 else olds:
        shutil.rmtree(p, ignore_errors=True)


def write_summary(home: Path, pid: str, name: str, summary: dict) -> None:
    runs = data_dir(home, pid) / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    cut = time.time() - RUNS_KEEP_DAYS * 86400
    for f in runs.glob("*.json"):
        try:
            if f.stat().st_mtime < cut:
                f.unlink()
        except OSError:
            pass
    (runs / f"{name}.json").write_text(json.dumps(summary, ensure_ascii=False, default=str), encoding="utf-8")
