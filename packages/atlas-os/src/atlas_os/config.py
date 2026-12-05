"""本机配置（方案 4.1、4.2）。

数据目录：环境变量 ATLAS_OS_HOME；没设时 Windows 用 %LOCALAPPDATA%\\GuhaiAtlasOS，其他系统用 ~/.guhai-atlas。
配置文件：<数据目录>/config.toml，只放不敏感的设置；密钥另存（以后的 secrets.bin），不写进这里。
没有配置文件时全部用默认值，第一次保存设置时才写文件。
"""
from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

DEFAULT_PORT = 17800
# 常见的通达信安装目录（首次启动向导自动找；找不到让用户自己选）
TDX_GUESSES = (r"C:\new_tdx", r"D:\new_tdx", r"C:\new_tdx64", r"D:\new_tdx64", r"C:\zd_zsone", r"D:\zd_zsone",
               r"C:\通达信", r"D:\通达信")


def home() -> Path:
    env = os.environ.get("ATLAS_OS_HOME")
    if env:
        return Path(env)
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "GuhaiAtlasOS"
    return Path.home() / ".guhai-atlas"


@dataclass
class Server:
    port: int = DEFAULT_PORT
    lan: bool = True              # 局域网访问默认打开（D6）；新设备要在电脑上确认或扫码配对


@dataclass
class Data:
    tdx_root: str = ""            # 通达信安装目录（含 vipdoc、T0002）；空 = 还没设置
    source: str = "tdx"           # 建库的数据来源：tdx（通达信本地目录）或插件数据源 plugin:<插件 id>#<数据源 id>（O2 第 3 批）
    panel_start: int = 20050101   # 面板库从哪天开始
    auto_build: bool = True       # 收盘后发现通达信有了新交易日的数据，自动重新建库（低优先级）


@dataclass
class Compute:
    workers: int = 0              # 计算子进程数；0 = 自动（CPU 核数的一半，最多 4）


# 内置的实时行情来源（D15：都在用户自己电脑上跑，平台不给用户传实时行情）；另外可以加插件数据源（plugin:<插件 id>#<id>）
QUOTE_SOURCES = ("tq", "tencent")
PLUGIN_SOURCE = re.compile(r"^plugin:[a-z0-9][a-z0-9-]{1,38}/[a-z0-9][a-z0-9-]{1,63}#[a-z0-9][a-z0-9-]{1,63}$")   # 同清单的 id 规则


def quote_source_ok(name) -> bool:
    return isinstance(name, str) and (name in QUOTE_SOURCES or bool(PLUGIN_SOURCE.match(name)))


@dataclass
class Quotes:
    sources: list = field(default_factory=lambda: list(QUOTE_SOURCES))   # 打开的来源，按先后顺序问；空 = 只用本地收盘价
    tq_anchor: str = "guhai_atlas_os.py"   # 通达信 PYPlugins/user 里的锚点文件名（也是通达信里显示的策略名）


@dataclass
class Market:
    """连接股海星图市场（O3，方案 5.1、D24）：市场地址不内置，在「连接市场」里填；设备名默认电脑名。令牌在 secrets.bin。"""
    url: str = ""
    device_name: str = ""


def market_url_ok(url) -> bool:
    return isinstance(url, str) and bool(re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?(/[^\s?#]*)?", url.strip()))


@dataclass
class Config:
    server: Server = field(default_factory=Server)
    data: Data = field(default_factory=Data)
    compute: Compute = field(default_factory=Compute)
    quotes: Quotes = field(default_factory=Quotes)
    market: Market = field(default_factory=Market)

    # ---- 路径 ---------------------------------------------------------- #
    @property
    def home(self) -> Path:
        return home()

    @property
    def db_path(self) -> Path:
        return self.home / "db" / "local.sqlite3"

    @property
    def panel_dir(self) -> Path:
        return self.home / "panel" / "daily"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def vipdoc(self) -> Path | None:
        return Path(self.data.tdx_root) / "vipdoc" if self.data.tdx_root else None

    @property
    def plugin_source(self) -> str | None:
        """建库用的插件数据源名（plugin:...）；用通达信时 None。"""
        s = self.data.source
        return s if isinstance(s, str) and PLUGIN_SOURCE.match(s) else None

    @property
    def source_dir(self) -> Path | None:
        """插件数据源的本机缓存目录（sources/<发布者>/<插件名>/<id>）。"""
        s = self.plugin_source
        if not s:
            return None
        pid, _, ds = s[len("plugin:"):].partition("#")
        pub, name = pid.split("/", 1)
        return self.home / "sources" / pub / name / ds

    def ensure_dirs(self) -> None:
        for p in (self.db_path.parent, self.panel_dir, self.logs_dir):
            p.mkdir(parents=True, exist_ok=True)


def _fill(cls, raw: dict):
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in (raw or {}).items() if k in names})


def load(path: Path | None = None) -> Config:
    p = path or home() / "config.toml"
    if not p.exists():
        return Config()
    raw = tomllib.loads(p.read_text(encoding="utf-8"))
    q = _fill(Quotes, raw.get("quotes"))
    q.sources = ([x for x in dict.fromkeys(q.sources) if quote_source_ok(x)] if isinstance(q.sources, list)
                 else list(QUOTE_SOURCES))
    d = _fill(Data, raw.get("data"))
    if not (d.source == "tdx" or (isinstance(d.source, str) and PLUGIN_SOURCE.match(d.source))):
        d.source = "tdx"
    m = _fill(Market, raw.get("market"))
    m.url = m.url.strip().rstrip("/") if market_url_ok(m.url) else ""
    m.device_name = m.device_name.strip()[:40] if isinstance(m.device_name, str) else ""
    return Config(_fill(Server, raw.get("server")), d, _fill(Compute, raw.get("compute")), q, m)


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    s = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def save(cfg: Config, path: Path | None = None) -> Path:
    """只写本模块认识的几个分区和字段；先写临时文件再替换。"""
    p = path or cfg.home / "config.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# 股海星图开源版的本机设置（界面里改，也可以手改；密钥不放这里）", ""]
    for section, obj in (("server", cfg.server), ("data", cfg.data), ("compute", cfg.compute), ("quotes", cfg.quotes),
                         ("market", cfg.market)):
        lines.append(f"[{section}]")
        lines += [f"{k} = {_toml_value(v)}" for k, v in asdict(obj).items()]
        lines.append("")
    tmp = p.with_suffix(".toml.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    os.replace(tmp, p)
    return p


def guess_tdx_root() -> str:
    """找一个有 vipdoc/sh/lday 的通达信目录；找不到返回空串。"""
    for g in TDX_GUESSES:
        if (Path(g) / "vipdoc" / "sh" / "lday").is_dir():
            return g
    return ""


def compute_workers(cfg: Config) -> int:
    if cfg.compute.workers > 0:
        return cfg.compute.workers
    return max(1, min(4, (os.cpu_count() or 2) // 2))
