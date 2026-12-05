"""`atlas plugin new`：按扩展点生成一个能直接通过检查和测试的插件骨架。

    atlas plugin new my-plugin --id me/my-plugin --kind layer,screener

生成：manifest.yaml、Python 包（包名＝发布者_插件名，连字符换成下划线，免得和标准库、别的插件重名）、web/ 前端文件、
tests/ 测试（用 atlas_sdk.testing）、README.md。许可证默认 MIT（清单 license 字段，自己改）。
"""
from __future__ import annotations

import re
from pathlib import Path

KINDS = ("layer", "screener", "datasource", "notifier", "page")
KIND_CN = {"layer": "K 线图层", "screener": "选股器", "datasource": "数据源", "notifier": "推送渠道", "page": "页面"}
ID = re.compile(r"^(?P<pub>[a-z0-9][a-z0-9-]{1,38})/(?P<name>[a-z0-9][a-z0-9-]{1,63})$")

# ---------------------------------------------------------------- 各扩展点的片段（__PKG__ 等占位符替换）
PROVIDES = {
    "layer": """  # K 线图层：引擎在本机插件进程里算（Python），web/layer.js 只说画成什么样
  engine: {entry: "__PKG__.engine:compute", periods: ["1d", "1w"], history: 500}
  layer: {entry: web/layer.js}
""",
    "screener": """  # 选股器：「条件选股」页面里能选；参数都是整数（名字大写）
  screener:
    - id: new-high
      title: N 日新高
      summary: 最新收盘价是最近 N 个交易日的最高收盘价。
      entry: "__PKG__.screen:new_high"
      params: [{name: N, label: 天数, help: 和最近多少个交易日比, min: 5, max: 250, default: 20}]
""",
    "datasource": """  # 数据源：在「本机设置」里选它建库、排进实时行情；fields 是用户要填的设置（secret 存本机密钥文件）
  datasource:
    - id: main
      title: __TITLE__
      entry: "__PKG__.source:fetch"
      serves: [daily, securities]
      timeout: 60
      fields:
        - {key: dir, label: 数据文件夹, type: text, required: true, help: 放 CSV 文件的文件夹}
""",
    "notifier": """  # 推送渠道：在「本机设置 · 消息推送」里填设置、打开；提醒按这里发出去
  notifier:
    - id: main
      title: __TITLE__
      entry: "__PKG__.push:send"
      fields:
        - {key: url, label: 接收地址, type: url, required: true, help: "https://example.com/hook"}
        - {key: token, label: 令牌, type: secret, required: false, help: 接收方要求的令牌}
""",
    "page": """  # 页面：导航里多一项；web/page.js 只画，数据用 ctx.data 取下面的数据函数
  page:
    - {id: main, entry: web/page.js, title: __TITLE__, icon: grid}
  data:
    - {id: summary, entry: "__PKG__.data:summary", market: true, params: [{name: n, type: int, default: 10, min: 1, max: 50}]}
""",
}
PERMS = {"layer": ["read:bars"], "screener": ["read:bars"], "datasource": [], "notifier": ["network:example.com"],
         "page": ["read:bars"]}

FILES = {
    "layer": {
        "__PKG__/engine.py": '''"""K 线引擎：在本机插件进程里算，web/layer.js 只画。同样的输入必须得到逐字节相同的结果（不用系统时钟、随机数）。

bars：只读的列式 K 线（t 是收线时刻的北京时间 Unix 秒；open/high/low/close/volume/amount），只给已收线的。
返回 JSON 能表示的普通结构（框架规范化后交给前端的 draw）。
"""
from atlas_core.plugin import Bars, Context

N = 20


def compute(bars: Bars, ctx: Context) -> dict:
    n = min(N, len(bars.t))
    hi_i = max(range(len(bars.t) - n, len(bars.t)), key=lambda i: (float(bars.high[i]), i))
    lo_i = min(range(len(bars.t) - n, len(bars.t)), key=lambda i: (float(bars.low[i]), -i))
    return {"n": n, "high": {"t": int(bars.t[hi_i]), "p": round(float(bars.high[hi_i]), 2)},
            "low": {"t": int(bars.t[lo_i]), "p": round(float(bars.low[lo_i]), 2)}}
''',
        "web/layer.js": """// K 线图层：只导出 options 和 draw(facts, ctx)，返回要画的线、框、标记，外壳统一画在主图上。
// 不能碰 document、window、浏览器存储（检查直接退回）。颜色用 ctx.theme 里的（跟着主题和涨跌色走）。
export const options = [
  { group: '标记', key: 'marks', label: '标出区间最高、最低', default: true },
]

export function draw(facts, ctx) {
  if (!ctx.options.marks) return {}
  return {
    markers: [
      { t: facts.high.t, p: facts.high.p, pos: 'above', shape: 'triangle', point: 'down', color: ctx.theme.rise, text: '高 ' + facts.high.p },
      { t: facts.low.t, p: facts.low.p, pos: 'below', shape: 'triangle', point: 'up', color: ctx.theme.fall, text: '低 ' + facts.low.p },
    ],
    legend: [{ color: ctx.theme.text, text: '最近 ' + facts.n + ' 根的最高、最低' }],
  }
}
""",
        "tests/test_engine.py": '''from pathlib import Path

from atlas_sdk.testing import Plugin, sample_bars

ROOT = Path(__file__).resolve().parents[1]


def test_marks_high_and_low():
    p = Plugin(ROOT)
    bars = sample_bars(120)
    facts = p.engine(bars)
    assert facts["n"] == 20
    assert facts["high"]["p"] == round(float(max(bars.high[-20:])), 2)
    assert facts["low"]["p"] == round(float(min(bars.low[-20:])), 2)


def test_same_input_same_output():
    p = Plugin(ROOT)
    assert p.engine(sample_bars(120, seed=3)) == p.engine(sample_bars(120, seed=3))
''',
    },
    "screener": {
        "__PKG__/screen.py": '''"""选股器：ctx.market 是全市场不复权日线（本机 K 线库），ctx.params 是用户填的参数（清单里声明的，都是整数）。

返回 {day, total, hits: [{symbol, note}]}：按选股范围筛、去掉 ST、补名称由框架做。数据还没有时抛 ValueError（界面显示这句话）。
"""


def new_high(ctx) -> dict:
    n = ctx.params["N"]
    days = ctx.market.trading_days()
    if not days:
        raise ValueError("本机还没有 K 线库")
    hits = []
    symbols = ctx.market.symbols()
    for s in symbols:
        d = ctx.market.raw_daily(s, start=days[max(0, len(days) - n - 5)])
        if d is None or len(d["c"]) < n or int(d["d"][-1]) != days[-1]:
            continue                                  # 停牌、新股：最近一天没有数据的不算
        c = d["c"][-n:]
        if c[-1] >= c.max():
            hits.append({"symbol": s, "note": f"收盘 {c[-1]:.2f}，{n} 日最高"})
    return {"day": str(days[-1]), "total": len(symbols), "hits": hits}
''',
        "tests/test_screen.py": '''from pathlib import Path

from atlas_sdk.testing import Plugin, SampleMarket, sample_bars

ROOT = Path(__file__).resolve().parents[1]


def test_new_high():
    up = sample_bars(60, "sh600001", seed=1)
    m = SampleMarket({"sh600001": up, "sz000002": sample_bars(60, "sz000002", seed=2)})
    out = Plugin(ROOT).screener("new-high", {"N": 20}, market=m)
    assert out["total"] == 2
    expect = float(up.close[-1]) >= float(max(up.close[-20:]))
    assert ("sh600001" in [h["symbol"] for h in out["hits"]]) == expect
''',
    },
    "datasource": {
        "__PKG__/source.py": '''"""数据源：按 ctx.params["what"] 返回数据，ctx.settings 是用户在「本机设置 · 数据源插件」里填的。

约定（完整的见插件开发者文档「数据源」一节）：
- universe：能给日线的代码列表，要含上证指数 sh000001；
- daily：params {symbols, start: YYYYMMDD} → {代码: {date, open, high, low, close, volume（股）, amount（元）}}，不复权、日期升序；
- securities：[{symbol, name, kind?, industry?, list_date?}]。
缺数据就不给、或抛错写明原因，不要补零、不要拿别的数冒充。这个骨架从文件夹里的 CSV 读（<代码>.csv：date,open,high,low,close,volume,amount）。
"""
import csv
from pathlib import Path


def _dir(ctx) -> Path:
    d = Path(str(ctx.settings.get("dir") or ""))
    if not d.is_dir():
        raise RuntimeError("设置里的数据文件夹不存在")
    return d


def _rows(path: Path, start: int) -> dict:
    out = {k: [] for k in ("date", "open", "high", "low", "close", "volume", "amount")}
    with path.open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            day = int(r["date"].replace("-", ""))
            if day >= start:
                out["date"].append(day)
                for k in ("open", "high", "low", "close", "volume", "amount"):
                    out[k].append(float(r[k]))
    return out


def fetch(ctx):
    what = ctx.params["what"]
    d = _dir(ctx)
    if what == "universe":
        return sorted(p.stem for p in d.glob("*.csv"))
    if what == "daily":
        start = int(ctx.params.get("start") or 0)
        return {s: _rows(d / f"{s}.csv", start) for s in ctx.params["symbols"] if (d / f"{s}.csv").is_file()}
    if what == "securities":
        return [{"symbol": p.stem, "name": p.stem.upper()} for p in sorted(d.glob("*.csv"))]
    raise RuntimeError(f"不提供 {what}")
''',
        "tests/test_source.py": '''from pathlib import Path

from atlas_sdk.testing import Plugin

ROOT = Path(__file__).resolve().parents[1]


def _write(d: Path, sym: str, rows):
    lines = ["date,open,high,low,close,volume,amount"] + [",".join(map(str, r)) for r in rows]
    (d / f"{sym}.csv").write_text("\\n".join(lines) + "\\n", encoding="utf-8")


def test_daily(tmp_path):
    _write(tmp_path, "sh000001", [("2025-01-02", 3300, 3320, 3290, 3310, 3e10, 4e11)])
    _write(tmp_path, "sh600519", [("2025-01-02", 1500, 1520, 1490, 1510, 3e6, 4.5e9),
                                  ("2025-01-03", 1510, 1530, 1500, 1525, 2.5e6, 3.8e9)])
    p = Plugin(ROOT)
    s = {"dir": str(tmp_path)}
    assert "sh000001" in p.datasource("main", "universe", settings=s)
    got = p.datasource("main", "daily", {"symbols": ["sh600519"], "start": 20250103}, settings=s)
    assert list(got["sh600519"]["date"]) == [20250103]
''',
    },
    "notifier": {
        "__PKG__/push.py": '''"""推送渠道：entry(ctx, message)。ctx.params 是用户填的设置（含密钥），message 是要发的消息：
{title, body, lines, url, tag, symbol, kind, source}。发不出去就抛错（框架记失败，不重试刷屏）。

联网只能连清单 permissions 里声明的 network:<域名>，并且用户安装时同意了；别的地址在运行时被拦下。
"""
import json
import urllib.request


def text_of(message: dict) -> str:
    parts = [message.get("title") or ""] + list(message.get("lines") or []) + ([message["body"]] if message.get("body") else [])
    return "\\n".join(p for p in parts if p)


def send(ctx, message: dict):
    body = json.dumps({"text": text_of(message)}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(ctx.params["url"], data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": "Bearer " + ctx.params["token"]} if ctx.params.get("token") else {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        if r.status != 200:
            raise RuntimeError(f"接收方返回 {r.status}")
    return {"sent": True}
''',
        "tests/test_push.py": '''from pathlib import Path

from atlas_sdk.testing import Plugin

ROOT = Path(__file__).resolve().parents[1]


class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_send(monkeypatch):
    sent = []
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=0: sent.append(req) or _Resp())
    out = Plugin(ROOT).notifier("main", {"url": "https://example.com/hook"}, {"title": "提醒", "lines": ["第一行"]})
    assert out == {"sent": True}
    assert "提醒" in sent[0].data.decode("utf-8")
''',
    },
    "page": {
        "__PKG__/data.py": '''"""数据函数：页面用 ctx.data('summary', {n}) 取。ctx.market 是全市场不复权日线（清单写了 market: true）。"""


def summary(ctx) -> dict:
    days = ctx.market.trading_days()
    if not days:
        raise ValueError("本机还没有 K 线库")
    rows = []
    for s in ctx.market.symbols():
        d = ctx.market.raw_daily(s, start=days[-2] if len(days) > 1 else days[-1])
        if d is None or len(d["c"]) < 2 or int(d["d"][-1]) != days[-1]:
            continue
        rows.append({"symbol": s, "pct": round(float(d["c"][-1] / d["c"][-2] - 1) * 100, 2)})
    rows.sort(key=lambda r: (-r["pct"], r["symbol"]))
    return {"day": days[-1], "rows": rows[: ctx.params["n"]]}
''',
        "web/page.js": """// 页面：export function mount(el, ctx) { ...; return 卸载函数 }。只在 el 里画，用组件库（ctx.ui.components），
// 数据用 ctx.data 取（不能自己 fetch）。页头由外壳画，状态写在 ctx.header({ sub })。
// 通达信模式（清单 page 的 tdx 不写或 true）：ctx.symbol 是通达信里当前的股票，ctx.jump(代码) 让通达信切过去。
export function mount(el, ctx) {
  const { h, render, useState, useEffect } = ctx.ui
  const { Button, Card, Table, Skeleton, ErrorState } = ctx.ui.components
  function Page() {
    const [out, setOut] = useState(null)
    const [err, setErr] = useState(null)
    useEffect(() => {
      ctx.data('summary', { n: 10 }).then((r) => { setOut(r.value); ctx.header({ sub: '数据日 ' + r.value.day }) }).catch(setErr)
    }, [])
    if (err) return h(ErrorState, { error: err })
    if (!out) return h(Skeleton, { height: 160 })
    return h(Card, { title: '涨幅前 10' + (ctx.symbol ? '（当前 ' + ctx.symbol + '）' : '') }, h(Table, {
      rowKey: 'symbol',
      columns: [
        { key: 'symbol', title: '代码', render: (r) => h(Button, { kind: 'ghost', size: 'sm', onClick: () => ctx.jump(r.symbol) }, r.symbol) },
        { key: 'pct', title: '涨幅 %', num: true },
      ],
      rows: out.rows,
    }))
  }
  render(h(Page, null), el)
  return () => render(null, el)
}
""",
        "tests/test_data.py": '''from pathlib import Path

from atlas_sdk.testing import Plugin, SampleMarket, sample_bars

ROOT = Path(__file__).resolve().parents[1]


def test_summary():
    m = SampleMarket({s: sample_bars(30, s, seed=i) for i, s in enumerate(["sh600001", "sh600002", "sz000003"])})
    out = Plugin(ROOT).data("summary", {"n": 2}, market=m)
    assert len(out["rows"]) == 2
    assert out["rows"][0]["pct"] >= out["rows"][1]["pct"]
''',
    },
}

MANIFEST = """# 插件清单：字段说明见股海星图开源版 docs/插件开发者文档.md 第 3 节
id: __PID__
name: __TITLE__
version: "0.1.0"
publisher: __PUB__
# 介绍：第一句话说清做什么（显示在插件列表里）；检查会退回承诺收益、引流这类禁用词
description: __TITLE__。
risk_level: tool
runtime: local
license: MIT
requires: {core: ">=0.1"}
permissions: __PERMS__
__NAV__provides:
__PROVIDES__"""

README = """# __TITLE__

__KINDS__插件（股海星图开源版）。

```
atlas plugin check .      # 清单、静态检查
atlas plugin test .       # 检查 + tests/ 里的测试
atlas plugin pack .       # 打成 dist/__NAME__-<版本>.atlaspkg
```

开发时在股海星图「插件中心 → 我的」里打开开发者模式，「关联本地文件夹」选这个目录：改了文件自动重新加载。
"""


def package_name(pid: str) -> str:
    m = ID.match(pid)
    if not m:
        raise ValueError("插件 id 写成「发布者/插件名」：小写字母、数字、连字符，例如 me/my-plugin")
    return (m["pub"] + "_" + m["name"]).replace("-", "_")


def create(dest: str | Path, pid: str, kinds: list[str], title: str | None = None) -> list[str]:
    """在 dest 生成插件骨架，返回写了哪些文件（相对路径）。dest 已经有东西时不覆盖，报错。"""
    dest = Path(dest)
    m = ID.match(pid or "")
    if not m:
        raise ValueError("插件 id 写成「发布者/插件名」：小写字母、数字、连字符，例如 me/my-plugin")
    bad = [k for k in kinds if k not in KINDS]
    if bad or not kinds:
        raise ValueError("扩展点可选：" + "、".join(f"{k}（{KIND_CN[k]}）" for k in KINDS))
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"{dest} 不是空目录：换一个目录，免得覆盖已有的文件")
    pkg = package_name(pid)
    title = (title or m["name"]).strip()[:16]
    perms = sorted({p for k in kinds for p in PERMS[k]})
    subst = {"__PID__": pid, "__PUB__": m["pub"], "__NAME__": m["name"], "__PKG__": pkg, "__TITLE__": title}

    def fill(s: str) -> str:
        for k, v in subst.items():
            s = s.replace(k, v)
        return s
    files = {"manifest.yaml": fill(MANIFEST.replace("__PERMS__", "[" + ", ".join(f'"{p}"' if ":" in p else p for p in perms) + "]")
                                   .replace("__NAV__", "navigation: {group: research, order: 50}\n" if "page" in kinds else "")
                                   .replace("__PROVIDES__", "".join(PROVIDES[k] for k in kinds))),
             "README.md": fill(README.replace("__KINDS__", "、".join(KIND_CN[k] for k in kinds))),
             "__PKG__/__init__.py": ""}
    for k in kinds:
        files.update(FILES[k])
    written = []
    for rel, text in files.items():
        p = dest / fill(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(fill(text).encode("utf-8"))
        written.append(fill(rel))
    return sorted(written)
