"""框架核心不得依赖平台专属代码（需求文档 17.7：以后要按 AGPL-3.0 拆出开源）。"""

import ast
from pathlib import Path

CORE = Path(__file__).resolve().parents[1] / "src" / "atlas_core"
FORBIDDEN = ("atlas_platform", "plugins")


def test_core_does_not_import_platform():
    bad = []
    for py in CORE.rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for n in names:
                if n.split(".")[0] in FORBIDDEN:
                    bad.append(f"{py.relative_to(CORE)}: {n}")
    assert not bad, bad
