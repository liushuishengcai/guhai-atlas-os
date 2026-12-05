"""本机业务库（SQLite，方案 4.2）。

- WAL 模式；一个进程里写操作串行（WRITE_LOCK），读不加锁；
- 连接用完显式关闭（Windows 上 `with sqlite3.connect()` 只管事务、不关连接，文件会一直被占着）；
- 表结构按版本号迁移（PRAGMA user_version），只往后加，不改已有的；
- 金额、成本、股数用 TEXT 存十进制字符串，读出来转 Decimal，避免浮点误差；
- 时间一律北京时间 ISO 字符串（MarketClock），不读系统本地时间。
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

WRITE_LOCK = threading.RLock()

MIGRATIONS: list[str] = [
    # 1：交易管理（对应平台 portfolio/schema.py，单用户，没有 user_id）
    """
    CREATE TABLE securities (
        symbol     TEXT PRIMARY KEY,                  -- sh600519
        code       TEXT NOT NULL,
        name       TEXT NOT NULL,
        kind       TEXT NOT NULL DEFAULT 'stock' CHECK (kind IN ('stock', 'index')),
        industry   TEXT NOT NULL DEFAULT '',
        is_st      INTEGER NOT NULL DEFAULT 0,
        status     TEXT NOT NULL DEFAULT 'active',
        list_date  INTEGER,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX securities_code ON securities (code);
    CREATE INDEX securities_name ON securities (name);

    CREATE TABLE portfolio_meta (
        id          INTEGER PRIMARY KEY CHECK (id = 1),
        total_asset TEXT,
        cash        TEXT,
        updated_at  TEXT NOT NULL
    );

    CREATE TABLE holdings (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol     TEXT NOT NULL UNIQUE,
        cost       TEXT NOT NULL,
        shares     TEXT NOT NULL,
        buy_date   TEXT,
        note       TEXT NOT NULL DEFAULT '',
        pos        INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    -- 持仓台账：只追加，触发器禁止修改和删除（平台 9.2）
    CREATE TABLE holding_log (
        id     INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol TEXT NOT NULL,
        action TEXT NOT NULL CHECK (action IN ('add', 'edit', 'remove', 'note', 'sell')),
        patch  TEXT NOT NULL DEFAULT '{}',
        state  TEXT,
        note   TEXT NOT NULL DEFAULT '',
        at     TEXT NOT NULL
    );
    CREATE INDEX holding_log_at ON holding_log (at DESC);
    CREATE TRIGGER holding_log_no_update BEFORE UPDATE ON holding_log
        BEGIN SELECT RAISE(ABORT, 'holding_log 只允许追加，不能修改或删除'); END;
    CREATE TRIGGER holding_log_no_delete BEFORE DELETE ON holding_log
        BEGIN SELECT RAISE(ABORT, 'holding_log 只允许追加，不能修改或删除'); END;

    CREATE TABLE watchlist (
        id                INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol            TEXT NOT NULL UNIQUE,
        source            TEXT NOT NULL DEFAULT '手动',
        reason            TEXT NOT NULL DEFAULT '',
        target_low        TEXT,
        target_high       TEXT,
        trigger_condition TEXT NOT NULL DEFAULT '',
        no_buy_condition  TEXT NOT NULL DEFAULT '',
        abandon_condition TEXT NOT NULL DEFAULT '',
        abandon_price     TEXT,
        risk_level        INTEGER CHECK (risk_level BETWEEN 1 AND 5),
        note              TEXT NOT NULL DEFAULT '',
        pos               INTEGER NOT NULL DEFAULT 0,
        created_at        TEXT NOT NULL,
        updated_at        TEXT NOT NULL
    );

    CREATE TABLE stock_notes (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        symbol     TEXT NOT NULL,
        content    TEXT NOT NULL CHECK (length(content) BETWEEN 1 AND 1000),
        created_at TEXT NOT NULL,
        deleted_at TEXT
    );
    CREATE INDEX stock_notes_symbol ON stock_notes (symbol, id DESC);

    CREATE TABLE pools (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL
    );
    CREATE TABLE pool_members (
        pool_id  INTEGER NOT NULL REFERENCES pools(id) ON DELETE CASCADE,
        symbol   TEXT NOT NULL,
        added_at TEXT NOT NULL,
        PRIMARY KEY (pool_id, symbol)
    );

    CREATE TABLE timing_notes (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        day        TEXT NOT NULL,
        body       TEXT NOT NULL,
        created_at TEXT NOT NULL,
        deleted_at TEXT
    );

    -- 本机设置（界面偏好、图表设置等，键值 JSON）
    CREATE TABLE settings (
        key        TEXT PRIMARY KEY,
        value      TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    """,
    # 2：局域网配对（方案 5.3 第 6 条）
    """
    CREATE TABLE paired_devices (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL,
        token_hash TEXT NOT NULL UNIQUE,              -- 设备令牌只存 SHA-256
        ip         TEXT NOT NULL DEFAULT '',
        ua         TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        last_seen  TEXT,
        revoked_at TEXT
    );
    """,
    # 3：证券表加场内基金（kind = fund）。SQLite 改不了 CHECK，换一张新表（数据原样搬过去）
    """
    CREATE TABLE securities_v3 (
        symbol     TEXT PRIMARY KEY,
        code       TEXT NOT NULL,
        name       TEXT NOT NULL,
        kind       TEXT NOT NULL DEFAULT 'stock' CHECK (kind IN ('stock', 'index', 'fund')),
        industry   TEXT NOT NULL DEFAULT '',
        is_st      INTEGER NOT NULL DEFAULT 0,
        status     TEXT NOT NULL DEFAULT 'active',
        list_date  INTEGER,
        updated_at TEXT NOT NULL
    );
    INSERT INTO securities_v3 SELECT symbol, code, name, kind, industry, is_st, status, list_date, updated_at FROM securities;
    DROP TABLE securities;
    ALTER TABLE securities_v3 RENAME TO securities;
    CREATE INDEX securities_code ON securities (code);
    CREATE INDEX securities_name ON securities (name);
    """,
    # 4：本地创作（O2 第 1 批；对应平台 creation/formulas、strategies、backtests 和 screen/service，单用户，JSON 存 TEXT）
    """
    CREATE TABLE user_formulas (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        kind       TEXT NOT NULL CHECK (kind IN ('indicator', 'screen')),
        name       TEXT NOT NULL,
        pane       TEXT NOT NULL DEFAULT 'sub' CHECK (pane IN ('main', 'sub')),
        source     TEXT NOT NULL,
        params     TEXT NOT NULL DEFAULT '[]',
        note       TEXT NOT NULL DEFAULT '',
        version    INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (kind, name)
    );
    CREATE TABLE user_formula_versions (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        formula_id INTEGER NOT NULL REFERENCES user_formulas(id) ON DELETE CASCADE,
        version    INTEGER NOT NULL,
        name       TEXT NOT NULL,
        pane       TEXT NOT NULL,
        source     TEXT NOT NULL,
        params     TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        UNIQUE (formula_id, version)
    );

    CREATE TABLE user_strategies (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        name       TEXT NOT NULL UNIQUE,
        note       TEXT NOT NULL DEFAULT '',
        version    INTEGER NOT NULL DEFAULT 1,
        definition TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE strategy_versions (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        strategy_id INTEGER NOT NULL REFERENCES user_strategies(id) ON DELETE CASCADE,
        version     INTEGER NOT NULL,
        definition  TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        UNIQUE (strategy_id, version)
    );

    CREATE TABLE backtest_runs (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        strategy_id INTEGER REFERENCES user_strategies(id) ON DELETE CASCADE,
        version     INTEGER NOT NULL DEFAULT 0,
        name        TEXT NOT NULL DEFAULT '',
        params      TEXT NOT NULL DEFAULT '{}',
        status      TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed')),
        error       TEXT NOT NULL DEFAULT '',
        summary     TEXT,
        result      TEXT,
        created_at  TEXT NOT NULL,
        finished_at TEXT
    );
    CREATE INDEX backtest_runs_strategy ON backtest_runs (strategy_id, id DESC);

    CREATE TABLE screen_runs (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL,                     -- me/formula 或插件 id（第 2 批）
        ref        TEXT NOT NULL DEFAULT '',          -- 公式 id 或选股器 id
        title      TEXT NOT NULL DEFAULT '',
        params     TEXT NOT NULL DEFAULT '{}',
        scope      TEXT NOT NULL DEFAULT '{}',
        scope_key  TEXT NOT NULL DEFAULT 'all',
        data_day   TEXT NOT NULL DEFAULT '',
        total      INTEGER NOT NULL DEFAULT 0,
        hits       TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL
    );
    """,
    # 5：插件管理器（O2 第 2 批）。文件在数据目录 plugins/<发布者>/<插件名>/<版本>/，这里记装了什么、从哪来、同意了哪些权限
    """
    CREATE TABLE plugin_installs (
        plugin_id    TEXT PRIMARY KEY,                -- 发布者/插件名
        version      TEXT NOT NULL,                   -- 当前用的版本（开发者模式的文件夹插件：清单里的版本）
        previous     TEXT,                            -- 上一个版本（回滚用；文件还在才能回滚）
        source       TEXT NOT NULL CHECK (source IN ('package', 'dev')),
        dev_path     TEXT,                            -- 开发者模式：本机文件夹
        signer       TEXT,                            -- 签名的公钥编号；没签名或不认识的公钥为空（只能在开发者模式里加载）
        sha256       TEXT,                            -- 包内容哈希
        granted      TEXT NOT NULL DEFAULT '[]',      -- 用户同意的权限（个人数据、发消息、联网）
        enabled      INTEGER NOT NULL DEFAULT 1,
        installed_at TEXT NOT NULL,
        updated_at   TEXT NOT NULL
    );
    CREATE TABLE plugin_options (
        plugin_id  TEXT PRIMARY KEY,
        options    TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL
    );
    CREATE TABLE plugin_storage (                     -- 插件私有存储（权限 storage）；卸载时默认保留，重装能接着用
        plugin_id  TEXT NOT NULL,
        key        TEXT NOT NULL,
        value      TEXT NOT NULL,
        size       INTEGER NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (plugin_id, key)
    );
    """,
    # 6：消息中心、推送渠道、插件定时任务（O2 第 3 批）
    """
    CREATE TABLE notifications (                      -- 站内消息（顶栏铃铛）：插件的定时任务、本机自己发的
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        source     TEXT NOT NULL,                     -- 插件 id；本机自己的消息为 local
        kind       TEXT NOT NULL DEFAULT 'info' CHECK (kind IN ('info', 'signal', 'account')),
        title      TEXT NOT NULL,
        lines      TEXT NOT NULL DEFAULT '[]',
        footer     TEXT NOT NULL DEFAULT '',
        risk       TEXT NOT NULL DEFAULT '',          -- 本机附的风险提示（signal 类）
        url        TEXT,
        dedup      TEXT,
        tag        TEXT,
        symbol     TEXT,
        created_at TEXT NOT NULL,
        read_at    TEXT,
        push_state TEXT NOT NULL DEFAULT 'pending',   -- pending / sent / failed / none（没有开着的推送渠道）
        push_info  TEXT                               -- 每个渠道的结果 {渠道: "ok" | 错误}
    );
    CREATE UNIQUE INDEX notifications_dedup ON notifications (source, dedup) WHERE dedup IS NOT NULL;
    CREATE INDEX notifications_unread ON notifications (read_at) WHERE read_at IS NULL;
    CREATE INDEX notifications_push ON notifications (push_state) WHERE push_state = 'pending';
    CREATE TABLE notifier_channels (                  -- 推送渠道（插件的 notifier）：开关、推哪些、设置（密钥另存 secrets.bin）
        channel    TEXT PRIMARY KEY,                  -- 插件 id#渠道 id
        enabled    INTEGER NOT NULL DEFAULT 0,
        scope      TEXT NOT NULL DEFAULT 'all' CHECK (scope IN ('all', 'signal')),
        settings   TEXT NOT NULL DEFAULT '{}',        -- 不是密钥的设置项
        updated_at TEXT NOT NULL
    );
    CREATE TABLE plugin_runs (                        -- 插件任务的每一次运行（定时的、自己点「运行」的）
        id          TEXT PRIMARY KEY,
        plugin_id   TEXT NOT NULL,
        job_id      TEXT NOT NULL,
        trigger     TEXT NOT NULL CHECK (trigger IN ('scheduled', 'manual')),
        run_date    TEXT NOT NULL,                    -- 算的是哪个交易日（北京时间 YYYY-MM-DD）
        round       TEXT,                             -- 一天多轮的任务：这一轮的时刻
        state       TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'failed')),
        params      TEXT NOT NULL DEFAULT '{}',
        result      TEXT,
        error       TEXT,
        queued_at   TEXT NOT NULL,
        started_at  TEXT,
        finished_at TEXT,
        seconds     REAL
    );
    CREATE INDEX plugin_runs_job ON plugin_runs (plugin_id, job_id, queued_at);
    CREATE TABLE job_schedule (                       -- 调度状态（拷自平台 scheduler/core.py 的 runs 表）：每个任务每个运行日一行
        job        TEXT NOT NULL,
        run_date   TEXT NOT NULL,
        status     TEXT NOT NULL,
        attempts   INTEGER NOT NULL DEFAULT 0,
        last_start TEXT,
        last_end   TEXT,
        next_try   TEXT,
        message    TEXT,
        PRIMARY KEY (job, run_date)
    );
    """,
    # 7：从市场下载的作品存成本地副本，记来源（O3 第 2 批）：{work_id, plugin_id, version, author, downloaded_at}，自己建的是 NULL
    """
    ALTER TABLE user_formulas ADD COLUMN origin TEXT;
    ALTER TABLE user_strategies ADD COLUMN origin TEXT;
    """,
    # 8：远程插件与收费作品（O3 第 3 批，remote.py）
    """
    CREATE TABLE remote_cache (                       -- 远程插件最近一次的结果：连不上市场时显示（带 stale），留 30 天
        key       TEXT PRIMARY KEY,
        plugin_id TEXT NOT NULL,
        value     TEXT NOT NULL,
        saved_at  TEXT NOT NULL
    );
    CREATE INDEX remote_cache_saved ON remote_cache (saved_at);
    CREATE TABLE remote_works (                       -- 在市场里添加的收费作品（记在账号上，这里是本机的一份；公式不在本机）
        work_id   INTEGER PRIMARY KEY,
        plugin_id TEXT NOT NULL,                      -- u<作者>/work-<作品>：计费、扣费确认用
        kind      TEXT NOT NULL CHECK (kind IN ('indicator', 'screen')),
        name      TEXT NOT NULL,
        pane      TEXT,
        params    TEXT NOT NULL DEFAULT '[]',
        author    TEXT,
        version   INTEGER,
        mine      INTEGER NOT NULL DEFAULT 0,         -- 自己的作品（自己用不扣费）
        added_at  TEXT NOT NULL
    );
    """,
    # 9：发布作品、订阅策略（O4，publish.py、signals.py）
    """
    CREATE TABLE published (                          -- 本机作品发布到市场后的对应：平台上的私有公式 / 策略、作品
        kind       TEXT NOT NULL CHECK (kind IN ('indicator', 'screen', 'strategy')),
        local_id   INTEGER NOT NULL,                  -- user_formulas.id 或 user_strategies.id
        market     TEXT NOT NULL,                     -- 发到哪个市场（市场地址；换了市场就不算）
        source_id  INTEGER NOT NULL,                  -- 平台上的私有公式 / 策略
        work_id    INTEGER,                           -- 平台上的作品
        version    INTEGER NOT NULL,                  -- 最近一次上传的本机版本（本机改了以后提示「有新改动」）
        updated_at TEXT NOT NULL,
        PRIMARY KEY (kind, local_id)
    );
    CREATE TABLE signal_seen (                        -- 订阅的策略看到哪天了（拉信号时带上，断线、关机后补最新一天）
        owner      TEXT NOT NULL,                     -- 哪次连接（市场给的设备号）：换账号、重新连接各记各的
        work_id    INTEGER NOT NULL,
        day        INTEGER NOT NULL,                  -- YYYYMMDD
        seen_at    TEXT NOT NULL,
        PRIMARY KEY (owner, work_id)
    );
    """,
]


def connect(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=10000")
    return c


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    @contextmanager
    def read(self):
        c = connect(self.path)
        try:
            yield c
        finally:
            c.close()

    @contextmanager
    def write(self):
        """一个事务：成功提交，出错回滚；同一进程里写操作串行。"""
        with WRITE_LOCK:
            c = connect(self.path)
            try:
                c.execute("BEGIN IMMEDIATE")
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            finally:
                c.close()

    def version(self) -> int:
        with self.read() as c:
            return c.execute("PRAGMA user_version").fetchone()[0]

    @property
    def home(self) -> Path:
        """数据目录（db/local.sqlite3 的上两级；测试里库文件直接放在临时目录时就是它所在的目录）。"""
        return self.path.parent.parent if self.path.parent.name == "db" else self.path.parent

    def migrate(self) -> int:
        with WRITE_LOCK:
            c = connect(self.path)
            try:
                v = c.execute("PRAGMA user_version").fetchone()[0]
                if 0 < v < len(MIGRATIONS):
                    # 升级表结构前先备份一份（升级失败会回滚，这份是多一层保险）
                    from atlas_core.clock import MarketClock

                    from .backup import Backups
                    Backups(self, self.home, MarketClock()).make(f"before-upgrade-v{v}")
                for i in range(v, len(MIGRATIONS)):
                    c.execute("BEGIN IMMEDIATE")
                    try:
                        for stmt in _split(MIGRATIONS[i]):
                            c.execute(stmt)
                        c.execute(f"PRAGMA user_version = {i + 1}")
                        c.execute("COMMIT")
                    except BaseException:
                        c.execute("ROLLBACK")
                        raise
                return len(MIGRATIONS)
            finally:
                c.close()


def _split(script: str) -> list[str]:
    """按分号切语句，触发器 BEGIN … END; 里的分号不切。"""
    out, buf, depth = [], [], 0
    for line in script.splitlines():
        s = line.strip()
        if not s or s.startswith("--"):
            continue
        buf.append(line)
        up = s.upper()
        if up.startswith("CREATE TRIGGER"):
            depth = 1
        if depth and up.endswith("END;"):
            depth = 0
            out.append("\n".join(buf))
            buf = []
            continue
        if not depth and s.endswith(";"):
            out.append("\n".join(buf))
            buf = []
    if buf and "".join(buf).strip():
        out.append("\n".join(buf))
    return out
