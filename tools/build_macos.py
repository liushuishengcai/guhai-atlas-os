"""打 macOS 免安装包（.app 独立应用 + zip，支持 Apple Silicon arm64 与 Intel x86_64）。

用法（macOS 上，仓库根目录，先 `cd web && npm run build`）：
    python3 tools/build_macos.py

产物在 var/build/：
    GuhaiAtlasOS-<版本>-macos-<arch>/
        股海星图.app          独立应用包（内嵌独立 Python 3.12、锁定依赖与前端，双击启动并打开浏览器）
        停止股海星图.command  一键停止后台服务
        使用说明.txt、LICENSE、LICENSE-EXCEPTION.md
    GuhaiAtlasOS-<版本>-macos-<arch>.zip
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "var" / "build"

README = """股海星图开源版 {version}（macOS {arch_label} 免安装包）

【首次打开提示】
本开源安装包暂未购买 Apple 开发者商业签名。如果双击「股海星图.app」提示「无法验证开发者」或「已损坏」：
- 方法一：右键点击「股海星图.app」→ 选择「打开」→ 弹窗中再点「打开」（只需一次）；
- 方法二：在「终端」执行以下命令移除隔离属性后双击打开：
    xattr -cr "股海星图.app"

【启动】双击「股海星图.app」，会自动在后台启动本地服务并打开浏览器进入 http://127.0.0.1:17800/ 。
        首次启动可按向导配置数据源（如安装 CSV 数据源插件或指定本地盘后数据目录）并选择是否连接市场（默认留空、可跳过）。
【停止】双击「停止股海星图.command」即可安全关闭后台服务。
【数据】持仓、观察池、台账、设置与 K 线面板库都保存在 ~/.guhai-atlas，不在这个文件夹里；
        可随时在设置页「备份与迁移」导出或恢复。
【手机】同一 Wi-Fi 下手机浏览器打开设置页显示的局域网地址，并在本机浏览器确认 6 位配对码即可使用。
【市场】默认不内置市场地址。如需连接股海星图市场，在「本机设置 → 连接市场」手动填入 https://gp.guhaivip.com 并扫码授权
        （若暂无市场账号，注册邀请码：8168E48D，一键注册：https://gp.guhaivip.com/#/login?tab=register&invite=8168E48D）。
【日志】~/.guhai-atlas/logs/macos-launcher.log

本软件按 AGPL-3.0 发布（附插件例外，见 LICENSE、LICENSE-EXCEPTION.md）。
官方网站：https://www.guhaivip.com
开源仓库：https://github.com/liushuishengcai/guhai-atlas-os
"""

INFO_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>zh_CN</string>
  <key>CFBundleDisplayName</key>
  <string>股海星图</string>
  <key>CFBundleExecutable</key>
  <string>GuhaiAtlasOS</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundleIdentifier</key>
  <string>com.guhai-atlas.os</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>股海星图</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>{version}</string>
  <key>CFBundleVersion</key>
  <string>{version}</string>
  <key>LSMinimumSystemVersion</key>
  <string>12.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
</dict>
</plist>
"""

LAUNCHER_SH = """#!/bin/bash
set -euo pipefail

APP_MACOS="$(cd "$(dirname "$0")" && pwd)"
APP_RES="$(cd "$APP_MACOS/../Resources" && pwd)"
PY="$APP_RES/python/bin/python3"
HOME_DIR="${ATLAS_OS_HOME:-$HOME/.guhai-atlas}"
LOG_DIR="$HOME_DIR/logs"
PID_FILE="$HOME_DIR/macos.pid"
mkdir -p "$LOG_DIR"

PORT=17800
if [ -f "$HOME_DIR/config.toml" ]; then
  CFG_PORT=$(awk -F'=' '/^port[[:space:]]*=/{gsub(/[^0-9]/,"",$2); if ($2!="") {print $2; exit}}' "$HOME_DIR/config.toml" || true)
  if [ -n "$CFG_PORT" ]; then
    PORT="$CFG_PORT"
  fi
fi

URL="http://127.0.0.1:${PORT}/"
PING_URL="http://127.0.0.1:${PORT}/api/v1/ping"

if curl -fsS --max-time 1 "$PING_URL" >/dev/null 2>&1; then
  open "$URL"
  exit 0
fi

export PYTHONUTF8=1
export PYTHONNOUSERSITE=1
export OPENBLAS_NUM_THREADS=1
export ATLAS_OS_HOME="$HOME_DIR"
export ATLAS_OS_WEB_DIST="$APP_RES/web"

nohup "$PY" -m atlas_os run >> "$LOG_DIR/macos-launcher.log" 2>&1 &
SRV_PID=$!
echo "$SRV_PID" > "$PID_FILE"

for _ in $(seq 1 40); do
  if curl -fsS --max-time 1 "$PING_URL" >/dev/null 2>&1; then
    open "$URL"
    exit 0
  fi
  if ! kill -0 "$SRV_PID" 2>/dev/null; then
    osascript -e "display alert \\"股海星图启动失败\\" message \\"请查看日志：$LOG_DIR/macos-launcher.log\\"" >/dev/null 2>&1 || true
    exit 1
  fi
  sleep 0.5
done

open "$URL"
"""

STOP_CMD = """#!/bin/bash
set -euo pipefail
HOME_DIR="${ATLAS_OS_HOME:-$HOME/.guhai-atlas}"
PID_FILE="$HOME_DIR/macos.pid"
STOPPED=0

if [ -f "$PID_FILE" ]; then
  PID="$(cat "$PID_FILE" 2>/dev/null || true)"
  if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
    kill "$PID" 2>/dev/null || true
    sleep 1
    kill -9 "$PID" 2>/dev/null || true
    STOPPED=1
  fi
  rm -f "$PID_FILE"
fi

if pgrep -f "atlas_os run" >/dev/null 2>&1; then
  pkill -f "atlas_os run" 2>/dev/null || true
  STOPPED=1
fi

if [ "$STOPPED" -eq 1 ]; then
  echo "股海星图开源版后台服务已停止。"
else
  echo "未检测到正在运行的股海星图开源版服务。"
fi
"""


def run(cmd: list, **kw) -> str:
    print("  $", " ".join(str(c) for c in cmd))
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if r.returncode:
        sys.exit(f"失败（{r.returncode}）：{r.stdout}\n{r.stderr}")
    return r.stdout


def version() -> str:
    t = (ROOT / "packages" / "atlas-os" / "src" / "atlas_os" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', t).group(1)


def find_standalone_python() -> Path:
    """获取 uv 管理的独立可迁移 Python 3.12 根目录。"""
    run(["uv", "python", "install", "3.12"])
    py_exe = Path(run(["uv", "python", "find", "--managed-python", "3.12"]).strip().splitlines()[-1]).resolve()
    # 结构：<py_root>/bin/python3.12
    py_root = py_exe.parents[1]
    if not (py_root / "lib").is_dir():
        sys.exit(f"找不到独立 Python 的 lib 目录：{py_root}")
    return py_root


def setup_python(dst: Path, src_root: Path) -> Path:
    shutil.copytree(src_root, dst, symlinks=True)
    # 清理运行用不上的标准库测试/GUI/头文件，显著减小体积
    for rel in (
        "include",
        "share",
        "lib/python3.12/test",
        "lib/python3.12/idlelib",
        "lib/python3.12/tkinter",
        "lib/python3.12/turtledemo",
        "lib/python3.12/ensurepip",
    ):
        p = dst / rel
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    py = dst / "bin" / "python3"
    if not py.exists():
        py = dst / "bin" / "python3.12"
    return py


def install_packages(py: Path, site: Path, tmp: Path) -> None:
    wheels = tmp / "wheels"
    for pkg in ("atlas-core", "atlas-os"):
        run(["uv", "build", "--wheel", "--package", pkg, "-o", wheels], cwd=ROOT)
    req = tmp / "requirements.txt"
    run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-dev",
            "--no-hashes",
            "--no-emit-workspace",
            "--package",
            "atlas-os",
            "-o",
            req,
        ],
        cwd=ROOT,
    )
    run(["uv", "pip", "install", "--python", py, "--target", site, "-r", req], cwd=ROOT)
    run(["uv", "pip", "install", "--python", py, "--target", site, "--no-deps", *sorted(wheels.glob("*.whl"))], cwd=ROOT)
    shutil.rmtree(site / "bin", ignore_errors=True)
    for d in list(site.rglob("__pycache__")):
        shutil.rmtree(d, ignore_errors=True)
    for pkg in ("numpy", "pandas"):
        if (site / pkg).is_dir():
            for d in sorted((site / pkg).rglob("tests"), reverse=True):
                if d.is_dir():
                    shutil.rmtree(d, ignore_errors=True)
    run([py, "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash", site])


def build_icns(dst_icns: Path, tmp: Path) -> None:
    src_png = ROOT / "web" / "public" / "icons" / "icon-512.png"
    iconset = tmp / "AppIcon.iconset"
    iconset.mkdir(parents=True, exist_ok=True)
    for size in (16, 32, 128, 256, 512):
        run(["sips", "-z", str(size), str(size), src_png, "--out", iconset / f"icon_{size}x{size}.png"])
        if size <= 256:
            s2 = size * 2
            run(["sips", "-z", str(s2), str(s2), src_png, "--out", iconset / f"icon_{size}x{size}@2x.png"])
    run(["iconutil", "-c", "icns", iconset, "-o", dst_icns])


def boundary_check(app_res: Path) -> None:
    spec = importlib.util.spec_from_file_location("tb", ROOT / "packages" / "atlas-os" / "tests" / "test_boundary.py")
    tb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tb)
    site = app_res / "python" / "lib" / "python3.12" / "site-packages"
    for bad in ("atlas_platform", "plugins", "dev-plugins"):
        if (site / bad).exists():
            sys.exit(f"包里不能有 {bad}")
    hits = []
    for base in (site / "atlas_os", site / "atlas_core", app_res / "web"):
        for f in base.rglob("*"):
            if f.suffix in (".py", ".html", ".js", ".css", ".json", ".toml", ".webmanifest", ".txt"):
                for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if tb.FORBIDDEN_TEXT.search(line):
                        hits.append(f"{f.relative_to(app_res)}:{i}")
    if hits:
        sys.exit("包里有不该出现的内容：\n" + "\n".join(hits[:20]))


def smoke(app_res: Path) -> dict:
    py = app_res / "python" / "bin" / "python3"
    code = (
        "import json, sys, atlas_os, atlas_core, uvicorn, sqlite3, cryptography, numpy\n"
        "from atlas_os.cli import _web_dist\n"
        "print(json.dumps({'python': sys.version.split()[0], 'atlas_os': atlas_os.__version__,"
        " 'web': str(_web_dist()), 'sqlite': sqlite3.sqlite_version}))"
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "PYTHONUTF8": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "ATLAS_OS_WEB_DIST": str(app_res / "web"),
    }
    info = json.loads(run([py, "-c", code], env=env).strip().splitlines()[-1])
    if info["web"] != str(app_res / "web"):
        sys.exit(f"包里找不对前端目录：{info}")
    return info


def make_exec(p: Path) -> None:
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def main() -> None:
    if sys.platform != "darwin":
        sys.exit("tools/build_macos.py 需要在 macOS 上运行")
    ap = argparse.ArgumentParser()
    ap.add_argument("--arch", default="", help="覆盖架构名（默认自动识别 arm64 / x86_64）")
    ap.add_argument("--keep", action="store_true", help="保留 var/build/tmp")
    a = ap.parse_args()

    arch = a.arch or ("arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64")
    arch_label = "Apple Silicon (arm64)" if arch == "arm64" else "Intel (x86_64)"
    ver = version()
    dist = ROOT / "web" / "dist"
    if not (dist / "modern" / "index.html").exists():
        sys.exit("先构建前端：cd web && npm run build")

    name = f"GuhaiAtlasOS-{ver}-macos-{arch}"
    out, tmp = BUILD / name, BUILD / f"tmp-macos-{arch}"
    for p in (out, tmp):
        if p.exists():
            shutil.rmtree(p)
        p.mkdir(parents=True, exist_ok=True)

    app = out / "股海星图.app"
    app_macos = app / "Contents" / "MacOS"
    app_res = app / "Contents" / "Resources"
    app_macos.mkdir(parents=True, exist_ok=True)
    app_res.mkdir(parents=True, exist_ok=True)

    print("1. 独立 Python 3.12")
    py_root = find_standalone_python()
    py = setup_python(app_res / "python", py_root)

    print("2. 程序和依赖")
    site = app_res / "python" / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    install_packages(py, site, tmp)

    print("3. 前端与图标")
    shutil.copytree(dist, app_res / "web")
    build_icns(app_res / "AppIcon.icns", tmp)

    print("4. 启动脚本与说明")
    (app / "Contents" / "Info.plist").write_bytes(INFO_PLIST.format(version=ver).encode("utf-8"))
    launcher = app_macos / "GuhaiAtlasOS"
    launcher.write_bytes(LAUNCHER_SH.encode("utf-8"))
    make_exec(launcher)

    stop_sh = out / "停止股海星图.command"
    stop_sh.write_bytes(STOP_CMD.encode("utf-8"))
    make_exec(stop_sh)

    (out / "使用说明.txt").write_bytes(README.format(version=ver, arch_label=arch_label).encode("utf-8"))
    for f in ("LICENSE", "LICENSE-EXCEPTION.md"):
        shutil.copy2(ROOT / f, out / f)

    print("5. 检查与冒烟")
    boundary_check(app_res)
    info = smoke(app_res)
    print("  ", info)

    print("6. 打包 zip（保留符号链接与可执行权限）")
    z = BUILD / f"{name}.zip"
    z.unlink(missing_ok=True)
    run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", out, z])
    if not a.keep:
        shutil.rmtree(tmp)

    sha = hashlib.sha256(z.read_bytes()).hexdigest()
    (BUILD / f"{name}.zip.sha256").write_text(f"{sha}  {z.name}\n", encoding="utf-8")
    print(f"完成：{z}\n  压缩包 {z.stat().st_size / 1048576:.1f} MB\n  SHA-256 {sha}")


if __name__ == "__main__":
    main()
