"""打 Windows 64 位免安装包（zip 解压即用）。

用法（仓库根目录，先 `cd web && npm run build`）：
    .venv\\Scripts\\python -X utf8 tools\\build_portable.py

产物在 var/build/：
    GuhaiAtlasOS-<版本>-win64/            解压后的样子（可以直接试）
    GuhaiAtlasOS-<版本>-win64.zip         发给用户的压缩包

包里：
    股海星图.exe        启动器（tools/portable/launcher.cs，用 Windows 自带的 .NET Framework csc.exe 编译）
    卸载.cmd            问是否保留数据，再删开机自启和程序文件夹
    python/             Python 3.12 官方嵌入版 + Lib/site-packages（atlas-core、atlas-os 和锁定版本的依赖）
    web/                前端（web/dist）
    portable.json       标记文件（desktop.py 认它）
    使用说明.txt、LICENSE、LICENSE-EXCEPTION.md

Python 3.12 从 3.12.11 起只发源码，3.12.10 是最后一个带 Windows 嵌入版的，按官网公布的 MD5 核对。
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "var" / "build"
CACHE = BUILD / "cache"
PY_VER = "3.12.10"
EMBED_URL = f"https://www.python.org/ftp/python/{PY_VER}/python-{PY_VER}-embed-amd64.zip"
EMBED_MD5 = "fe8ef205f2e9c3ba44d0cf9954e1abd3"           # python.org 3.12.10 发布页公布的
CSC = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
EXTRAS = ("tq", "desktop")

README = """股海星图开源版 {version}（Windows 64 位免安装包）

【启动】双击「股海星图.exe」。第一次会打开浏览器进入设置向导：选通达信安装目录、建 K 线库、连接市场（可以跳过），
        并在桌面上建「股海星图」快捷方式（以后双击它启动；删了不会再自动建）。
        之后股海星图在右下角托盘里运行，点托盘图标打开；托盘菜单里可以设「开机自动启动」「桌面快捷方式」、退出。
【数据】持仓、台账、观察池、设置、K 线库都在 %LOCALAPPDATA%\\GuhaiAtlasOS，不在这个文件夹里。
        设置页「备份与迁移」每天自动备份，也可以下载备份带到新电脑上导入。
【升级】在托盘里退出股海星图，删掉旧文件夹，把新版本解压到原来的位置，双击「股海星图.exe」；数据不用动。
        解压到别的位置也行：旧文件夹删掉后第一次启动新版本，桌面快捷方式和开机自启会自动改指向新版本。
【卸载】先在托盘里退出，再双击「卸载.cmd」，会问是否同时删除数据。
【手机】设置页打开「局域网访问」，手机浏览器打开设置页里的地址，在电脑上确认配对。
【端口】默认 http://127.0.0.1:17800/ ，被占用时改 %LOCALAPPDATA%\\GuhaiAtlasOS\\config.toml 的 [server] port。
【实时行情】腾讯行情直接从这台电脑取；通达信本地 TQ 要先打开并登录通达信，再在设置页启用。
           股海星图平台不给开源版传实时数据。
【连接市场】默认不内置市场地址（可完全离线/本地使用）。如需连接股海星图市场，在「本机设置 → 连接市场」
           手动填入 https://gp.guhaivip.com 并扫码授权（注册邀请码：8168E48D）。

本软件按 AGPL-3.0 发布（附插件例外，见 LICENSE、LICENSE-EXCEPTION.md）。内嵌的 Python 和第三方库各有许可证，
见 python\\LICENSE.txt 和 python\\Lib\\site-packages\\*.dist-info。
"""

UNINSTALL_CMD = '@echo off\r\nset PYTHONUTF8=1\r\nstart "" "%~dp0python\\pythonw.exe" -m atlas_os uninstall\r\n'


def run(cmd: list, **kw) -> str:
    print("  $", " ".join(str(c) for c in cmd))
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if r.returncode:
        sys.exit(f"失败（{r.returncode}）：{r.stdout}\n{r.stderr}")
    return r.stdout


def version() -> str:
    t = (ROOT / "packages" / "atlas-os" / "src" / "atlas_os" / "__init__.py").read_text(encoding="utf-8")
    return re.search(r'__version__ = "([^"]+)"', t).group(1)


def fetch_embed() -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    z = CACHE / Path(EMBED_URL).name
    if not z.exists():
        print("下载", EMBED_URL)
        req = urllib.request.Request(EMBED_URL, headers={"User-Agent": "guhai-atlas-os-build"})
        with urllib.request.urlopen(req, timeout=120) as r, open(z.with_suffix(".part"), "wb") as f:
            shutil.copyfileobj(r, f)
        z.with_suffix(".part").replace(z)
    md5 = hashlib.md5(z.read_bytes()).hexdigest()                     # noqa: S324（官网只给 MD5）
    if md5 != EMBED_MD5:
        z.unlink()
        sys.exit(f"{z.name} 的 MD5 是 {md5}，和官网公布的 {EMBED_MD5} 对不上，已删掉，请重试")
    return z


def setup_python(dst: Path, embed: Path) -> Path:
    with zipfile.ZipFile(embed) as z:
        z.extractall(dst)
    pth = dst / "python312._pth"
    pth.write_text("python312.zip\n.\nLib\\site-packages\nimport site\n", encoding="ascii")
    (dst / "Lib" / "site-packages").mkdir(parents=True)
    return dst / "python.exe"


def install_packages(py: Path, site: Path, tmp: Path) -> None:
    wheels = tmp / "wheels"
    for pkg in ("atlas-core", "atlas-os"):
        run(["uv", "build", "--wheel", "--package", pkg, "-o", wheels], cwd=ROOT)
    req = tmp / "requirements.txt"
    run(["uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-emit-workspace", "--package", "atlas-os",
         *[a for e in EXTRAS for a in ("--extra", e)], "-o", req], cwd=ROOT)
    run(["uv", "pip", "install", "--python", py, "--target", site, "-r", req], cwd=ROOT)
    run(["uv", "pip", "install", "--python", py, "--target", site, "--no-deps", *sorted(wheels.glob("*.whl"))], cwd=ROOT)
    shutil.rmtree(site / "bin", ignore_errors=True)                  # 带绝对路径的命令行脚本，包里用不上
    for d in site.rglob("__pycache__"):
        shutil.rmtree(d, ignore_errors=True)
    for pkg in ("pandas", "numpy"):                                  # 库自带的测试（约 55 MB），运行用不上
        for d in sorted((site / pkg).rglob("tests"), reverse=True):
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
    # 预编译：校验方式用 unchecked-hash（解压后的文件时间对不上也照样用，不往程序文件夹里写）
    run([py, "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash", site])


def build_launcher(out: Path, tmp: Path) -> None:
    if not CSC.exists():
        sys.exit(f"找不到 {CSC}（Windows 自带的 .NET Framework 4 编译器）")
    from PIL import Image
    ico = tmp / "icon.ico"
    Image.open(ROOT / "web" / "public" / "icons" / "icon-512.png").convert("RGBA").save(
        ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    exe = tmp / "launcher.exe"
    run([CSC, "/nologo", "/target:winexe", "/codepage:65001", "/optimize+", f"/win32icon:{ico}", f"/out:{exe}",
         "/r:System.Windows.Forms.dll", ROOT / "tools" / "portable" / "launcher.cs"])
    shutil.copy2(exe, out / "股海星图.exe")


def boundary_check(out: Path) -> None:
    """包里我们自己的部分（atlas_os、atlas_core、web）也不能有平台专属代码、内部地址、密钥变量名。"""
    spec = importlib.util.spec_from_file_location("tb", ROOT / "packages" / "atlas-os" / "tests" / "test_boundary.py")
    tb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tb)
    site = out / "python" / "Lib" / "site-packages"
    for bad in ("atlas_platform", "plugins", "dev-plugins"):
        if (site / bad).exists():
            sys.exit(f"包里不能有 {bad}")
    hits = []
    for base in (site / "atlas_os", site / "atlas_core", out / "web"):
        for f in base.rglob("*"):
            if f.suffix in (".py", ".html", ".js", ".css", ".json", ".toml", ".webmanifest", ".txt"):
                for i, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                    if tb.FORBIDDEN_TEXT.search(line):
                        hits.append(f"{f.relative_to(out)}:{i}")
    if hits:
        sys.exit("包里有不该出现的内容：\n" + "\n".join(hits[:20]))


def smoke(out: Path) -> dict:
    py = out / "python" / "python.exe"
    code = ("import json, sys, atlas_os, atlas_core, pystray, PIL, pandas, uvicorn, sqlite3\n"
            "from atlas_os.cli import _web_dist\n"
            "from atlas_os.desktop import portable_root\n"
            "print(json.dumps({'python': sys.version.split()[0], 'atlas_os': atlas_os.__version__,"
            " 'web': str(_web_dist()), 'root': str(portable_root()), 'sqlite': sqlite3.sqlite_version,"
            " 'pandas': pandas.__version__}))")
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("VIRTUAL_ENV", None)
    info = json.loads(run([py, "-c", code], env=env).strip().splitlines()[-1])
    if info["root"] != str(out) or info["web"] != str(out / "web"):
        sys.exit(f"包里找不对自己的位置：{info}")
    return info


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true", help="保留 var/build/tmp（排查用）")
    a = ap.parse_args()
    ver = version()
    dist = ROOT / "web" / "dist"
    if not (dist / "modern" / "index.html").exists() or not (dist / "legacy" / "index.html").exists():
        sys.exit("先构建前端：cd web && npm run build")
    name = f"GuhaiAtlasOS-{ver}-win64"
    out, tmp = BUILD / name, BUILD / "tmp"
    for p in (out, tmp):                     # 只清空里面（文件夹本身可能正被资源管理器、终端占着）
        p.mkdir(parents=True, exist_ok=True)
        for c in p.iterdir():
            shutil.rmtree(c) if c.is_dir() and not c.is_symlink() else c.unlink()
    print("1. Python", PY_VER, "嵌入版")
    py = setup_python(out / "python", fetch_embed())
    print("2. 程序和依赖")
    install_packages(py, out / "python" / "Lib" / "site-packages", tmp)
    print("3. 前端")
    shutil.copytree(dist, out / "web")
    print("4. 启动器")
    build_launcher(out, tmp)
    from atlas_core.clock import MarketClock
    (out / "portable.json").write_text(json.dumps({
        "app": "guhai-atlas-os", "version": ver, "python": PY_VER,
        "built_at": MarketClock().now().isoformat(timespec="seconds")}, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "使用说明.txt").write_bytes(README.format(version=ver).replace("\n", "\r\n").encode("utf-8-sig"))
    (out / "卸载.cmd").write_bytes(UNINSTALL_CMD.encode("ascii"))
    for f in ("LICENSE", "LICENSE-EXCEPTION.md"):
        shutil.copy2(ROOT / f, out / f)
    print("5. 检查")
    boundary_check(out)
    info = smoke(out)
    print("  ", info)
    print("6. 压缩")
    z = BUILD / f"{name}.zip"
    z.unlink(missing_ok=True)
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for f in sorted(out.rglob("*")):
            if f.is_file():
                zf.write(f, Path(name) / f.relative_to(out))
    if not a.keep:
        shutil.rmtree(tmp)
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    sha = hashlib.sha256(z.read_bytes()).hexdigest()
    print(f"完成：{z}\n  压缩包 {z.stat().st_size / 1048576:.1f} MB，解压后 {size / 1048576:.1f} MB\n  SHA-256 {sha}")


if __name__ == "__main__":
    main()
