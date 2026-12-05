"""本地调试命令（7.6）：python -m atlas_core.plugin check <插件目录>

依次：校验清单 → 加载入口 → 跑金样逐字节对比。退出码 0 表示全部通过。
"""
from __future__ import annotations

import sys
from pathlib import Path

from .manifest import load_manifest
from .testing import load_plugin, run_golden


def check(root: Path) -> int:
    m = load_manifest(root, strict=False)
    if not m.ok:
        print(f"清单不合规（{len(m.issues)} 项）：")
        for i in m.issues:
            print("  -", i)
        return 1
    print(f"清单通过：{m.id} {m.version}")
    kinds = [k for k in ("engine", "indicator", "screener", "block") if m.provides(k)]
    if not kinds:
        print("无计算入口，跳过金样")
        return 0
    p = load_plugin(root, kinds[0])
    golden = root / (m.raw.get("tests") or {}).get("golden", "tests/golden")
    res = run_golden(p, golden)
    for r in res:
        print(f"  {'通过' if r.ok else '不一致'}  {r.case}（{r.size} 字节）")
        if not r.ok:
            print("   ", r.detail.replace("\n", "\n    "))
    print(f"金样 {sum(r.ok for r in res)}/{len(res)} 逐字节一致")
    return 0 if res and all(r.ok for r in res) else 1


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "check":
        print(__doc__)
        return 2
    return check(Path(argv[1]))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
