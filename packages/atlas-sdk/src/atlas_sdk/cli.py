"""命令行 `atlas plugin new / check / test / pack / publish`（方案 3.1、8.3）。

    atlas plugin new <目录> --id 发布者/插件名 --kind layer,screener [--title 名称]
    atlas plugin check <目录>                 清单校验 + 静态检查（错误会被退回；提醒由审核员看）
    atlas plugin test <目录>                  check + 金样（有 engine 和 tests/golden 时）+ tests/ 里的测试（pytest）
    atlas plugin pack <目录> [-o 输出目录]     check 通过后打成 .atlaspkg（不签名：装的时候要开开发者模式）
    atlas plugin publish <目录或 .atlaspkg> [--port 17800]
                                              交给股海星图市场审核（O4 第 3 批）：目录先 check 再打包；经本机正在运行的
                                              股海星图开源版上传（它连着市场、有 publish 授权），审核进度在「开发者中心」看

退出码：0 通过，1 没通过，2 用法不对。也可以 python -m atlas_sdk plugin ...。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import __version__


def _say(s: str = "") -> None:
    print(s, flush=True)


def _report(rep: dict) -> None:
    title = f"{rep.get('id') or '（清单读不出）'} {rep.get('version') or ''}".strip()
    _say(f"检查 {title}：扫描了 {rep['scanned']} 个代码文件")
    if rep["errors"]:
        _say(f"错误 {len(rep['errors'])} 项（提交会被退回，要改）：")
        for e in rep["errors"]:
            _say("  ✗ " + e)
    if rep["natives"]:
        _say("本机库：")
        for e in rep["natives"]:
            _say("  ! " + e)
    if rep["warnings"]:
        _say(f"提醒 {len(rep['warnings'])} 项（审核员会看，自己先确认）：")
        for w in rep["warnings"]:
            _say("  · " + w)
    _say("检查通过" if rep["ok"] else "检查没通过")


def cmd_new(a) -> int:
    from .scaffold import create
    kinds = [k.strip() for k in a.kind.split(",") if k.strip()]
    try:
        files = create(a.dir, a.id, kinds, a.title)
    except (ValueError, FileExistsError) as e:
        _say(str(e))
        return 2
    _say(f"已生成 {a.dir}：")
    for f in files:
        _say("  " + f)
    _say(f"下一步：atlas plugin test {a.dir}")
    return 0


def cmd_check(a) -> int:
    from .review import check
    rep = check(Path(a.dir), a.prev)
    _report(rep)
    return 0 if rep["ok"] else 1


def _golden(root: Path, raw: dict) -> int | None:
    """有 engine 和金样目录时逐字节比对（atlas_core.plugin.testing.run_golden）。没有金样返回 None。"""
    if not (raw.get("provides") or {}).get("engine"):
        return None
    gdir = root / ((raw.get("tests") or {}).get("golden") or "tests/golden")
    if not gdir.is_dir() or not any(gdir.glob("*.input.json")):
        return None
    from atlas_core.plugin.testing import run_golden

    from .testing import golden_plugin
    sys.path.insert(0, str(root))
    try:
        res = run_golden(golden_plugin(root), gdir)
    finally:
        sys.path.remove(str(root))
    for r in res:
        _say(f"  {'一致' if r.ok else '不一致'}  {r.case}（{r.size} 字节）")
        if not r.ok:
            _say("    " + r.detail.replace("\n", "\n    "))
    _say(f"金样 {sum(r.ok for r in res)}/{len(res)} 逐字节一致")
    return 0 if res and all(r.ok for r in res) else 1


def run_pytest(root: Path, timeout: int = 1800) -> tuple[int, str]:
    """在插件目录里跑 tests/（插件目录加到 PYTHONPATH，用当前的 Python）。→ (退出码, 输出)"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("OPENBLAS_NUM_THREADS", "1")
    try:
        # -o addopts=：不受插件目录外层（比如放在别的仓库里）的 pytest 配置影响
        p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=", "--rootdir", str(root),
                            "--import-mode=importlib", str(root / "tests")],
                           cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, f"超过 {timeout} 秒没跑完"
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def cmd_test(a) -> int:
    from .review import check
    root = Path(a.dir).resolve()
    rep = check(root)
    _report(rep)
    if not rep["ok"]:
        return 1
    from .review import manifest_issues
    raw, _ = manifest_issues(root)
    bad = 0
    g = _golden(root, raw)
    if g:
        bad += 1
    if not (root / "tests").is_dir():
        _say("没有 tests/ 目录：写几个测试（atlas_sdk.testing），提交审核时要跑")
        return 1
    try:
        import pytest  # noqa: F401
    except ImportError:
        _say("没装 pytest：pip install pytest 后再跑")
        return 1
    _say("跑 tests/ ……")
    code, out = run_pytest(root)
    _say(out.rstrip()[-4000:])
    if code not in (0,):
        bad += 1
    _say("全部通过" if not bad else "没通过")
    return 0 if not bad else 1


def cmd_pack(a) -> int:
    from .review import check
    root = Path(a.dir).resolve()
    rep = check(root)
    if not rep["ok"]:
        _report(rep)
        return 1
    try:
        from atlas_os.plugins.package import build
    except ImportError:
        _say("打包要装股海星图开源版（atlas-os）")
        return 1
    raw = build(root)
    out = Path(a.out).resolve() if a.out else root / "dist"
    out.mkdir(parents=True, exist_ok=True)
    name = str(rep["id"]).split("/")[-1]
    f = out / f"{name}-{rep['version']}.atlaspkg"
    f.write_bytes(raw)
    _say(f"已打包：{f}（{len(raw) // 1024 + 1} KB，没签名：在「插件中心 → 我的」里打开开发者模式后从文件安装）")
    if rep["warnings"]:
        _say(f"另有 {len(rep['warnings'])} 项提醒，atlas plugin check 看详情")
    return 0


def _local_api(port: int):
    """本机正在运行的开源版：取入口页里的本机令牌（只有本机访问才给），返回 (调接口的函数)。"""
    import json
    import re
    import urllib.error
    import urllib.request
    base = f"http://127.0.0.1:{port}"
    try:
        with urllib.request.urlopen(base + "/", timeout=10) as r:
            html = r.read().decode("utf-8", "replace")
    except (OSError, urllib.error.URLError) as e:
        raise SystemExit(f"连不上本机的股海星图开源版（{base}）：先启动它，端口不是 17800 的用 --port（{e}）") from None
    m = re.search(r'name="atlas-local-token" content="([^"]+)"', html)
    if not m:
        raise SystemExit("本机的股海星图开源版没给本机令牌（前端没构建？）")

    def call(method: str, path: str, body=None, timeout: float = 180.0) -> dict:
        req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode("utf-8") if body is not None else None,
                                     headers={"x-atlas-token": m.group(1), "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read().decode("utf-8"))
            except ValueError:
                return {"error": {"code": "http", "message": f"HTTP {e.code}"}}
    return call


def cmd_publish(a) -> int:
    import base64
    src = Path(a.path).resolve()
    if src.is_dir():
        from .review import check
        rep = check(src)
        if not rep["ok"]:
            _report(rep)
            return 1
        try:
            from atlas_os.plugins.package import build
        except ImportError:
            _say("打包要装股海星图开源版（atlas-os）")
            return 1
        raw, name = build(src), f"{str(rep['id']).split('/')[-1]}-{rep['version']}.atlaspkg"
    elif src.is_file():
        raw, name = src.read_bytes(), src.name
    else:
        _say(f"没有这个目录或文件：{src}")
        return 2
    call = _local_api(a.port)
    out = call("POST", "/api/v1/publish/plugin-packages", {"filename": name, "data": base64.b64encode(raw).decode("ascii")})
    if "error" in out:
        e = out["error"]
        _say(f"没交上去：{e.get('message') or e.get('code')}")
        return 1
    _say(f"已交给市场审核：{name}（{len(raw) // 1024 + 1} KB）。审核进度在开源版「开发者中心 → 插件包」里看")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="atlas", description=f"股海星图插件开发工具 {__version__}")
    sub = ap.add_subparsers(dest="group")
    pl = sub.add_parser("plugin", help="插件：new / check / test / pack / publish")
    ps = pl.add_subparsers(dest="cmd")
    p = ps.add_parser("new", help="生成插件骨架")
    p.add_argument("dir")
    p.add_argument("--id", required=True, help="发布者/插件名，例如 me/my-plugin")
    p.add_argument("--kind", default="layer", help="扩展点，逗号分隔：layer、screener、datasource、notifier、page")
    p.add_argument("--title", default=None, help="插件名称（默认用插件名）")
    p.set_defaults(fn=cmd_new)
    p = ps.add_parser("check", help="清单校验 + 静态检查")
    p.add_argument("dir", nargs="?", default=".")
    p.add_argument("--prev", default=None, help="上一个通过的版本号（新版本要比它高）")
    p.set_defaults(fn=cmd_check)
    p = ps.add_parser("test", help="检查 + 金样 + tests/")
    p.add_argument("dir", nargs="?", default=".")
    p.set_defaults(fn=cmd_test)
    p = ps.add_parser("pack", help="打成 .atlaspkg")
    p.add_argument("dir", nargs="?", default=".")
    p.add_argument("-o", "--out", default=None, help="输出目录（默认 <插件目录>/dist）")
    p.set_defaults(fn=cmd_pack)
    p = ps.add_parser("publish", help="交给股海星图市场审核（经本机运行的开源版）")
    p.add_argument("path", nargs="?", default=".", help="插件目录（先检查再打包）或打好的 .atlaspkg")
    p.add_argument("--port", type=int, default=17800, help="本机开源版的端口（默认 17800）")
    p.set_defaults(fn=cmd_publish)
    a = ap.parse_args(argv)
    if a.group != "plugin" or not getattr(a, "cmd", None):
        ap.print_help()
        return 2
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
