"""插件提交前的自动检查（开源部分，方案 3.2「plugins/review.py 的静态检查开源进 SDK」）：`atlas plugin check` 用。

规则拷自平台 atlas_platform/plugins/review.py（平台提交 5003698）的 scan_python、scan_js、scan_design、LAYER_BAD、
obfuscation、banned_words、check；对照平台更新时别覆盖掉下面这些开源版的改动：
- 清单按本机模式校验（atlas_core 的 validate(local=True)），再加开源版本机另外查的（数据源的设置项 fields）；
- 本机插件（runtime: local）在清单里声明了 network:<域名> 的，联网模块不算错误、列为提醒（真正放不放行看用户安装时同意没有，
  运行时审计钩子只放行这些域名）；没声明的照旧是错误；
- 本机插件不能带本机库（.dll / .so / .pyd，ctypes / cffi）：本机代码看不到源码，审核过不了；
- 试运行（插件自带的测试）不在这里跑，`atlas plugin test` 跑；
- 没有「版本号要高于上一个通过的版本」（本机不知道市场上的版本），`check(prev_version=...)` 可以传。

检查结论 {ok, errors, warnings, natives, scanned}：errors 不为空时提交会被直接退回；warnings 由审核员看，自己先过一遍。
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

SOURCE_MAX = 300_000
NET_MODULES = {"socket", "ssl", "http", "urllib", "urllib2", "urllib3", "requests", "httpx", "aiohttp", "ftplib", "smtplib",
               "poplib", "imaplib", "telnetlib", "xmlrpc", "websocket", "websockets", "paramiko", "asyncio.streams"}
NATIVE_MODULES = {"ctypes", "cffi"}
NATIVE_SUFFIX = (".dll", ".so", ".pyd", ".dylib")
BAD_MODULES = {"subprocess": "起进程", "winreg": "读写注册表",
               "_winapi": "调用系统接口", "pty": "起终端", "webbrowser": "打开浏览器", "shlex": "拼命令行"}
BAD_OS = {"system", "popen", "execv", "execve", "execl", "execlp", "execvp", "spawnv", "spawnl", "startfile", "fork", "kill"}
WARN_OS = {"remove", "unlink", "rmdir", "removedirs", "chmod", "chown", "rename", "renames"}
WARN_CALLS = {"eval": "执行字符串代码", "exec": "执行字符串代码", "compile": "编译字符串代码", "__import__": "动态导入"}
WARN_MODULES = {"importlib": "动态导入", "pickle": "反序列化（只应读自己写的文件）", "multiprocessing": "多进程（只应在定时任务里用）",
                "shutil": "复制、删除文件", "tempfile": "临时文件", "marshal": "反序列化"}
JS_BAD = [(r"\bfetch\s*\(", "联网（fetch）"), (r"XMLHttpRequest", "联网（XMLHttpRequest）"), (r"\bWebSocket\b", "联网（WebSocket）"),
          (r"\bEventSource\b", "联网（EventSource）"), (r"sendBeacon", "联网（sendBeacon）"), (r"\beval\s*\(", "执行字符串代码"),
          (r"new\s+Function\s*\(", "执行字符串代码"), (r"\bimport\s*\(", "动态加载代码"), (r"document\.cookie", "读 Cookie")]
JS_WARN = [(r"localStorage|sessionStorage|indexedDB", "浏览器本地存储"), (r"\bpostMessage\s*\(", "跨窗口消息")]
# 界面规范：只查页面、卡片、表格列这些界面文件，K 线图层（provides.layer）自己画图不查。错误直接退回；提醒给审核员看
DESIGN_BAD = [
    (r"\bfunction\s+renderMarkdown\b|from\s+['\"]\./md\.js['\"]",
     "长文要用平台的 Markdown 组件（ctx.ui.components.Markdown），插件不要自带渲染器（设计规范 6.1）"),
    (r"\bh\(\s*['\"]h1['\"]|<h1[\s>]",
     "页面标题由平台页头显示，插件里不要再写 h1；数据日期、定稿时间用 ctx.header({ sub }) 填（设计规范 6.2）"),
    (r"\bdocument\.(?:body|head|documentElement|querySelector(?:All)?|getElementById|getElementsBy\w+)\b",
     "插件只能操作自己的容器（mount(el, ctx) 的 el，用 el.querySelector），不能读写页面的其他部分（插件开发者文档第 6 节）"),
    (r"\bdocument\.createElement\(\s*['\"](?:link|script|iframe)['\"]",
     "不能往页面里插 link、script、iframe：样式用平台组件和工具类，数据用 ctx.data（插件开发者文档第 6 节）"),
    (r"position\s*:\s*['\"]?fixed",
     "不能用 position: fixed（会盖住页面）：弹窗、抽屉用组件库的 Modal、Drawer（插件开发者文档第 6 节）"),
    (r"\blocation\.(?:href|hash|pathname|search)\s*=(?!=)|\blocation\.(?:assign|replace|reload)\s*\(|\bhistory\.(?:pushState|replaceState)\s*\(",
     "不能直接改网址：跳转用 ctx.navigate(hash)（插件开发者文档第 6 节）"),
]
# K 线图层文件：只导出 options 和 draw(facts, ctx)，由外壳画在图上；碰页面、窗口、浏览器存储一律退回
LAYER_BAD = [
    (r"\b(?:document|window|localStorage|sessionStorage|navigator)\s*\.",
     "K 线图层只返回要画的线、框、标记（draw(facts, ctx)），外壳统一画在图上；不能读写页面、窗口和浏览器存储（插件开发者文档第 4.1 节）"),
]
_FS = r"(?:12|13|14|15|16|17|18|20|22|24|26|28|32)"
DESIGN_WARN = [
    (r"['\"]#[0-9a-fA-F]{3,8}['\"]|\b(?:rgb|rgba|hsl|hsla)\(\s*\d",
     "写死了颜色：用设计令牌 var(--…)；图表系列色用 --ma-1…5、--series-1，卡片底色用 tone（设计规范 2、3.2）"),
    (r"fontSize\s*:\s*['\"]?(?!" + _FS + r"(?:px)?['\"]?[\s,}])\d+|font-size\s*:\s*(?!" + _FS + r"px)\d+px",
     "字号不在规范里（12/13/14/15/16/20/24/32 等），用组件或 var(--fs-…)（设计规范 3.1）"),
    (r"\bh\(\s*['\"]table['\"]|<table[\s>]",
     "自己画了表格：长表格用组件库的 Table（自带固定高度、表头吸顶），或放进 Card scroll（设计规范 6.3）"),
    (r"\bh\(\s*['\"]style['\"]|<style[\s>]|createElement\(\s*['\"]style['\"]",
     "往页面里插了样式表：布局用工具类和组件；确实需要的（比如打印样式）在提交说明里写清，选择器只能作用在自己的容器里（设计规范 6.4）"),
    (r"!important", "用了 !important：可能压过外壳样式，审核员确认只作用在插件自己的容器里（例如打印样式）"),
]
BANNED_WORDS = ["保本", "稳赚", "包涨", "必涨", "稳涨", "内幕", "加群", "微信号", "加微信", "QQ群", "收益承诺", "保证收益", "零风险",
                "官方", "平台推荐"]
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git", "dist", ".venv", "node_modules"}


def _ver(v: str) -> tuple:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", v or "")
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def _comments_out(text: str) -> str:
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)       # 注释里的字不算


# ---------------------------------------------------------------- 各项扫描（拷自平台）
def scan_python(path: str, text: str, natives: list | None = None, *, network_ok: bool = False) -> tuple[list, list]:
    """network_ok：本机插件声明了 network:<域名>（开源版加的），联网模块列为提醒。"""
    errors, warns = [], []
    natives = natives if natives is not None else []
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        return [f"{path}:{e.lineno} 语法错误"], []
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            mods = [node.module]
        for m in mods:
            top = m.split(".")[0]
            if top in NATIVE_MODULES:
                natives.append(f"{path}:{node.lineno} 调用本机库（{m}）")
            elif top in NET_MODULES or m in NET_MODULES:
                if network_ok:
                    warns.append(f"{path}:{node.lineno} 联网模块 {m}（清单声明了联网域名，运行时只放行这些域名）")
                else:
                    errors.append(f"{path}:{node.lineno} 联网模块 {m}（要联网先在清单 permissions 里声明 network:<域名>）")
            elif top in BAD_MODULES:
                errors.append(f"{path}:{node.lineno} {BAD_MODULES[top]}（{m}）")
            elif top in WARN_MODULES:
                warns.append(f"{path}:{node.lineno} {WARN_MODULES[top]}（{m}）")
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in WARN_CALLS:
                warns.append(f"{path}:{node.lineno} {WARN_CALLS[f.id]}（{f.id}）")
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "os" and f.attr in BAD_OS:
                errors.append(f"{path}:{node.lineno} 系统调用 os.{f.attr}")
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "os" and f.attr in WARN_OS:
                warns.append(f"{path}:{node.lineno} 删改文件（os.{f.attr}）")
            if isinstance(f, ast.Attribute) and f.attr in ("write_text", "write_bytes", "unlink", "rmdir", "touch"):
                warns.append(f"{path}:{node.lineno} 写文件（.{f.attr}）")
            if isinstance(f, ast.Name) and f.id == "open":
                mode = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else None
                kw = next((k.value.value for k in node.keywords if k.arg == "mode" and isinstance(k.value, ast.Constant)), None)
                mode = mode or kw or "r"
                if isinstance(mode, str) and any(c in mode for c in "wax+"):
                    warns.append(f"{path}:{node.lineno} 写文件（open 模式 {mode}）")
    return errors, warns


def scan_js(path: str, text: str) -> tuple[list, list]:
    errors, warns = [], []
    clean = _comments_out(text)
    for pat, why in JS_BAD:
        for m in re.finditer(pat, clean):
            errors.append(f"{path}:{clean.count(chr(10), 0, m.start()) + 1} {why}")
    for pat, why in JS_WARN:
        if re.search(pat, clean):
            warns.append(f"{path} {why}")
    return errors, warns


def scan_design(path: str, text: str) -> tuple[list, list]:
    """界面规范：页面、卡片、表格列的前端文件。"""
    errors, warns = [], []
    clean = _comments_out(text)
    for pat, why in DESIGN_BAD:
        for m in re.finditer(pat, clean):
            errors.append(f"{path}:{clean.count(chr(10), 0, m.start()) + 1} {why}")
    for pat, why in DESIGN_WARN:
        n = len(re.findall(pat, clean))
        if n:
            warns.append(f"{path} {why}（{n} 处）")
    return errors, warns


def scan_layer(path: str, text: str) -> list:
    clean = _comments_out(text)
    return [f"{path}:{clean.count(chr(10), 0, m.start()) + 1} {why}" for pat, why in LAYER_BAD for m in re.finditer(pat, clean)]


def _as_list(x) -> list:
    return x if isinstance(x, list) else [x] if x else []


def layer_files(manifest: dict) -> set:
    """K 线图层的前端文件（自己在图上画，不按页面的界面规范查）。"""
    out = set()
    for it in _as_list((manifest.get("provides") or {}).get("layer")):
        if isinstance(it, dict):
            out |= {str(it[k]) for k in ("entry", "web") if isinstance(it.get(k), str)}
    return out


def obfuscation(path: str, text: str) -> list:
    out = []
    if any(len(line) > 3000 for line in text.splitlines()) and not path.endswith(".json"):
        out.append(f"{path} 有超长的行（疑似压缩或混淆）")
    if re.search(r"[A-Za-z0-9+/]{2000,}={0,2}", text):
        out.append(f"{path} 有大段 base64（疑似藏代码或数据）")
    return out


def banned_words(manifest: dict) -> list:
    texts = [str(manifest.get("name") or ""), str(manifest.get("description") or "")]
    for x in (manifest.get("provides") or {}).values():
        for it in (x if isinstance(x, list) else [x]):
            if isinstance(it, dict):
                texts += [str(it.get(k) or "") for k in ("title", "summary")]
    for s in manifest.get("settings") or []:
        if isinstance(s, dict):
            texts += [str(s.get("label") or ""), str(s.get("help") or "")]
    found = sorted({w for w in BANNED_WORDS for t in texts if w in t})
    return [f"介绍或名称里有禁用词「{w}」" for w in found]


# ---------------------------------------------------------------- 整个插件目录
def source_files(root: Path) -> list[str]:
    """要检查的文件（相对路径），跳过缓存、虚拟环境、打出来的包。"""
    out = []
    for p in sorted(root.rglob("*"), key=lambda x: x.relative_to(root).as_posix()):
        rel = p.relative_to(root)
        if p.is_file() and not any(part in SKIP_DIRS for part in rel.parts) and p.suffix not in (".pyc", ".pyo", ".atlaspkg"):
            out.append(rel.as_posix())
    return out


def manifest_issues(root: Path) -> tuple[dict, list[str]]:
    """清单：atlas_core 的本机模式校验 + 开源版本机另外查的。→ (清单原文, 问题列表)"""
    from atlas_core.plugin.manifest import load_manifest
    p = root / "manifest.yaml"
    if not p.is_file():
        return {}, ["没有 manifest.yaml（插件目录的根上要有清单）"]
    try:
        m = load_manifest(root, strict=False, local=True)
    except Exception as e:  # noqa: BLE001  YAML 写错等：如实告诉作者
        return {}, [f"读不出 manifest.yaml：{type(e).__name__}: {e}"[:300]]
    issues = [str(i) for i in m.issues]
    try:
        from atlas_os.plugins.catalog import local_issues
    except ImportError:                       # 只装了 SDK 没装运行时：本机另外的检查跳过（装开源版后再查）
        local_issues = None
    if local_issues is not None and isinstance(m.raw, dict):
        issues += local_issues(m.raw)
    return (m.raw if isinstance(m.raw, dict) else {}), issues


def check(root: str | Path, prev_version: str | None = None) -> dict:
    """自动检查报告：{ok, id, version, errors, warnings, natives, scanned}。"""
    root = Path(root)
    raw, issues = manifest_issues(root)
    errors = [f"清单：{i}" for i in issues]
    warns: list[str] = []
    if prev_version and _ver(str(raw.get("version", ""))) <= _ver(prev_version):
        errors.append(f"版本号 {raw.get('version')} 要高于已通过的 {prev_version}")
    errors += banned_words(raw)
    local = raw.get("runtime") == "local"
    network_ok = local and any(isinstance(p, str) and p.startswith("network:") for p in raw.get("permissions") or [])
    layers = layer_files(raw)
    files = source_files(root) if root.is_dir() else []
    natives = [f"{p} 本机库" for p in files if p.lower().endswith(NATIVE_SUFFIX)]
    scanned = 0
    for p in files:
        if p.lower().endswith(NATIVE_SUFFIX) or p.startswith("tests/"):
            continue                                    # 测试代码不随插件运行（golden 数据也不查）
        full = root / p
        if full.stat().st_size > SOURCE_MAX * 4:
            continue
        text = full.read_text(encoding="utf-8", errors="replace")
        e, w = [], []
        if p.endswith(".py"):
            e, w = scan_python(p, text, natives, network_ok=network_ok)
            scanned += 1
        elif p.endswith((".js", ".mjs")):
            e, w = scan_js(p, text)
            if p in layers:
                e = e + scan_layer(p, text)
            elif p.startswith("web/"):
                de, dw = scan_design(p, text)
                e, w = e + de, w + dw
            scanned += 1
        errors += e
        warns += w + obfuscation(p, text)
    if natives and raw.get("runtime") != "trusted":
        errors.append("插件不能带本机库（.dll、.so、.pyd，ctypes、cffi）：本机代码看不到源码，过不了审查")
    return {"ok": not errors, "id": raw.get("id"), "version": raw.get("version"), "errors": errors, "warnings": warns,
            "natives": natives, "scanned": scanned}
