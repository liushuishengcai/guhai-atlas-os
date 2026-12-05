"""开源版边界测试：不得依赖闭源平台专属模块，不得出现内网地址或密钥变量名。"""
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "atlas_os"
REPO = Path(__file__).resolve().parents[3]
WEB = REPO / "web"
PY_ROOTS = [ROOT, REPO / "packages" / "atlas-sdk" / "src" / "atlas_sdk", REPO / "examples" / "plugins"]
FORBIDDEN_IMPORTS = ("atlas_platform", "plugins")
FORBIDDEN_TEXT = re.compile(r"192\.168\.\d+\.\d+|ATLAS_(PG_PASSWORD|SESSION_SECRET|AI_SECRET)")


def test_no_platform_imports():
    bad = []
    for py in (f for r in PY_ROOTS for f in r.rglob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            bad += [f"{py.name}: {n}" for n in names if n.split(".")[0] in FORBIDDEN_IMPORTS]
    assert not bad, bad


def _web_files():
    """前端源码（不含 node_modules、dist）。"""
    if not WEB.is_dir():
        return []
    out = [f for d in ("src", "public", "scripts") if (WEB / d).is_dir() for f in (WEB / d).rglob("*")]
    return out + [WEB / n for n in ("index.html", "tdx.html", "vite.config.js", "package.json") if (WEB / n).exists()]


def test_no_internal_text():
    bad = []
    for f in [f for r in PY_ROOTS for f in r.rglob("*")] + _web_files():
        if f.suffix in (".py", ".html", ".js", ".jsx", ".mjs", ".css", ".toml", ".json", ".webmanifest", ".yaml", ".md"):
            for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if FORBIDDEN_TEXT.search(line):
                    bad.append(f"{f.name}:{i}")
    assert not bad, bad
