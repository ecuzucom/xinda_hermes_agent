"""SQLite 落库层：建表、幂等写入、增量指纹、就地补列迁移。

落库原则：
- **幂等**：同一 `call_id` / `task_id` 重复写入覆盖，不产生重复行。
- **可增量**：`ingest_state` 记录每个源文件的指纹，未变化的文件直接跳过。
- **不落原文**：所有文本字段在写入前已脱敏截断（见 util.safe_text）。
- **可演进**：`CREATE TABLE IF NOT EXISTS` 不会给已存在的表补新列，因此每次
  `init_db` 都按 `SCHEMA_COLUMNS` 做一次 `ALTER TABLE ADD COLUMN` 差量迁移——
  老库就地升级不丢数据，新库一次建全。

时间口径（全仓统一）：`*_at` / `ts` 一律是 `util.norm_ts` 归一后的
`YYYY-MM-DDTHH:MM:SS` 文本。该形态**字典序即时间序**，所以状态机可以直接用
字符串比较做新鲜度判定，不必在 SQL 里做时间函数换算。
"""
from __future__ import annotations

import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterable

from .util import now_iso

DEFAULT_DB = Path(os.environ.get(
    "HERMES_BOARD_DB",
    Path(__file__).resolve().parent.parent / "state" / "board.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS ingest_state (
    source_ref TEXT PRIMARY KEY,
    cli         TEXT,
    fingerprint TEXT,
    ingested_at TEXT,
    records     INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS sessions (
    session_key      TEXT PRIMARY KEY,
    cli              TEXT,
    source_ref       TEXT,
    project          TEXT,
    cwd              TEXT,
    branch           TEXT,
    model            TEXT,
    started_at       TEXT,
    ended_at         TEXT,
    status           TEXT,
    archived         INTEGER DEFAULT 0,
    title            TEXT,
    message_count    INTEGER DEFAULT 0,
    tool_call_count  INTEGER DEFAULT 0,
    api_call_count   INTEGER DEFAULT 0,
    input_tokens     INTEGER DEFAULT 0,
    output_tokens    INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0,
    reasoning_tokens INTEGER DEFAULT 0,
    cost_usd         REAL,
    compression_count INTEGER DEFAULT 0,
    data_completeness TEXT,
    ingested_at      TEXT,
    -- 事件流源（segments）补齐的维度
    provider         TEXT,
    last_event_at    TEXT,
    session_id       TEXT,
    run_id           TEXT,
    permission_mode  TEXT,
    cli_version      TEXT,
    ctx_len          INTEGER,
    prompt_summary   TEXT,
    output_summary   TEXT,
    tool_trace       TEXT,
    n_turns          INTEGER DEFAULT 0,
    n_loops          INTEGER DEFAULT 0,
    n_tool_err       INTEGER DEFAULT 0,
    n_model_fail     INTEGER DEFAULT 0,
    n_permission     INTEGER DEFAULT 0,
    n_human_permission INTEGER DEFAULT 0,
    duration_ms      INTEGER,
    is_subagent      INTEGER DEFAULT 0,
    restored         INTEGER DEFAULT 0,
    first_seen_at    TEXT,
    updated_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_cli ON sessions(cli);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at);

CREATE TABLE IF NOT EXISTS tasks (
    task_id          TEXT PRIMARY KEY,
    session_key      TEXT,
    session_id       TEXT,
    cli              TEXT,
    seq              INTEGER,
    instruction_digest TEXT,
    instruction_head TEXT,
    started_at       TEXT,
    ended_at         TEXT,
    duration_ms      INTEGER,
    status           TEXT,
    error_type       TEXT,
    error_fingerprint TEXT,
    needs_human      INTEGER DEFAULT 0,
    input_tokens     INTEGER DEFAULT 0,
    output_tokens    INTEGER DEFAULT 0,
    tool_count       INTEGER DEFAULT 0,
    model_count      INTEGER DEFAULT 0,
    error_count      INTEGER DEFAULT 0,
    continuation_count INTEGER DEFAULT 0,
    archived         INTEGER DEFAULT 0,
    -- 事件流源与八态状态机补齐的维度
    run_id           TEXT,
    turn_id          TEXT,
    origin           TEXT,
    project          TEXT,
    model            TEXT,
    provider         TEXT,
    title            TEXT,
    status_reason    TEXT,
    source_status    TEXT,
    error_detail     TEXT,
    detail           TEXT,
    queued_at        TEXT,
    loop_count       INTEGER DEFAULT 0,
    num_turns        INTEGER DEFAULT 0,
    is_subagent      INTEGER DEFAULT 0,
    permission_mode  TEXT,
    human_wait_ms    REAL,
    tokens_before_compact INTEGER DEFAULT 0,
    exit_code        INTEGER,
    tool_error_count INTEGER DEFAULT 0,
    model_error_count INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0,
    cache_write_tokens INTEGER DEFAULT 0,
    outcome_summary  TEXT,
    task_type        TEXT,
    prompt_profile   TEXT,
    updated_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_session ON tasks(session_key);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_started ON tasks(started_at);
CREATE INDEX IF NOT EXISTS idx_tasks_cli ON tasks(cli);
CREATE INDEX IF NOT EXISTS idx_tasks_errtype ON tasks(error_type);
CREATE INDEX IF NOT EXISTS idx_tasks_tasktype ON tasks(task_type);
CREATE INDEX IF NOT EXISTS idx_tasks_prompt ON tasks(prompt_profile);

CREATE TABLE IF NOT EXISTS tool_calls (
    call_id      TEXT PRIMARY KEY,
    task_id      TEXT,
    session_key  TEXT,
    cli          TEXT,
    tool_name    TEXT,
    tool_kind    TEXT,
    call_ref     TEXT,
    input_digest TEXT,
    input_head   TEXT,
    output_digest TEXT,
    exit_code    INTEGER,
    duration_ms  INTEGER,
    is_error     INTEGER DEFAULT 0,
    error_type   TEXT,
    ts           TEXT,
    -- 工具链深挖维度（重复调用识别 / 权限等待 / 输出体量）
    finished_at  TEXT,
    status       TEXT,
    aborted      INTEGER DEFAULT 0,
    input_bytes  INTEGER,
    output_chars INTEGER,
    output_bytes INTEGER,
    err_text     TEXT,
    repeat_seq   INTEGER,
    repeat_count INTEGER DEFAULT 0,
    repeat_key   TEXT,
    related_to_outcome INTEGER DEFAULT 0,
    cwd          TEXT,
    shell_type   TEXT,
    permission_source TEXT,
    allowed      INTEGER,
    human_wait_ms REAL,
    is_mcp       INTEGER DEFAULT 0,
    updated_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_tool_task ON tool_calls(task_id);
CREATE INDEX IF NOT EXISTS idx_tool_error ON tool_calls(is_error);
CREATE INDEX IF NOT EXISTS idx_tool_name ON tool_calls(tool_name);
CREATE INDEX IF NOT EXISTS idx_tool_repeat ON tool_calls(repeat_count);
CREATE INDEX IF NOT EXISTS idx_tool_ts ON tool_calls(ts);

CREATE TABLE IF NOT EXISTS model_calls (
    call_id       TEXT PRIMARY KEY,
    task_id       TEXT,
    session_key   TEXT,
    cli           TEXT,
    provider      TEXT,
    model         TEXT,
    endpoint_kind TEXT,
    ts            TEXT,
    duration_ms   INTEGER,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    context_window INTEGER,
    max_output    INTEGER,
    finish_reason TEXT,
    http_status   INTEGER,
    error_type    TEXT,
    api_calls     INTEGER DEFAULT 1,
    estimated     INTEGER DEFAULT 0,
    -- 重试链 / 缓存 / 端点归因（大模型调用分析维度）
    finished_at   TEXT,
    request_id    TEXT,
    request_index INTEGER,
    attempt       INTEGER,
    max_attempts  INTEGER,
    retryable     INTEGER,
    will_retry    INTEGER,
    error_kind    TEXT,
    error_code    TEXT,
    error_message TEXT,
    error_chain   TEXT,
    aborted       INTEGER DEFAULT 0,
    empty_body    INTEGER DEFAULT 0,
    truncated     INTEGER DEFAULT 0,
    attribution   TEXT,
    cache_read    INTEGER DEFAULT 0,
    cache_write   INTEGER DEFAULT 0,
    endpoint      TEXT,
    remote        TEXT,
    request_message_count INTEGER,
    tool_schema_count INTEGER,
    stop_reason   TEXT,
    updated_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_model_task ON model_calls(task_id);
CREATE INDEX IF NOT EXISTS idx_model_name ON model_calls(model);
CREATE INDEX IF NOT EXISTS idx_model_ts ON model_calls(ts);
CREATE INDEX IF NOT EXISTS idx_model_status ON model_calls(http_status);

CREATE TABLE IF NOT EXISTS issues (
    issue_id    TEXT PRIMARY KEY,
    category    TEXT,
    severity    TEXT,
    fingerprint TEXT UNIQUE,
    title       TEXT,
    cli         TEXT,
    occurrences INTEGER DEFAULT 0,
    first_seen  TEXT,
    last_seen   TEXT,
    impact      TEXT,
    repro       TEXT,
    suggestion  TEXT,
    priority    TEXT,
    evidence_refs TEXT,
    -- 影响面与生命周期（问题闭环跟踪）
    subtype     TEXT,
    detail      TEXT,
    affected_tasks TEXT,
    affected_sessions TEXT,
    affected_clis TEXT,
    project     TEXT,
    status      TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_issues_category ON issues(category);
CREATE INDEX IF NOT EXISTS idx_issues_priority ON issues(priority);

CREATE TABLE IF NOT EXISTS lessons (
    lesson_id   TEXT PRIMARY KEY,
    kind        TEXT,
    pattern     TEXT,
    recommended_cli TEXT,
    recommended_model TEXT,
    tools       TEXT,
    prompt_strategy TEXT,
    isolation   TEXT,
    timeout     TEXT,
    gate        TEXT,
    evidence    TEXT,
    confidence  REAL,
    status      TEXT,
    created_at  TEXT,
    -- 经验沉淀扩展：作用域 / 正文 / 证据任务 / 来源指纹
    scope       TEXT,
    title       TEXT,
    body        TEXT,
    evidence_tasks TEXT,
    source      TEXT,
    source_digest  TEXT,
    sample_size INTEGER,
    metrics_json   TEXT,
    approved_at    TEXT,
    rejected_at    TEXT,
    updated_at  TEXT
);

CREATE TABLE IF NOT EXISTS reports (
    report_id    TEXT PRIMARY KEY,
    kind         TEXT,
    generated_at TEXT,
    window_start TEXT,
    window_end   TEXT,
    path         TEXT,
    summary_json TEXT
);

-- 异常 / 压缩 / 审批事件：任务失败堆栈与「上下文压缩」的证据链
CREATE TABLE IF NOT EXISTS events (
    event_key   TEXT PRIMARY KEY,
    cli         TEXT,
    session_key TEXT,
    task_id     TEXT,
    ts          TEXT,
    level       TEXT,
    type        TEXT,
    turn_id     TEXT,
    loop_id     TEXT,
    request_id  TEXT,
    call_ref    TEXT,
    text        TEXT,
    detail      TEXT,
    schema_version TEXT,
    event_id    TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(type);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_key);

-- 进程存活探针：区分「还在跑」与「进程已退但没写终态」
CREATE TABLE IF NOT EXISTS runs (
    run_id       TEXT PRIMARY KEY,
    cli          TEXT,
    pid          INTEGER,
    ppid         INTEGER,
    process_role TEXT,
    cli_version  TEXT,
    node_version TEXT,
    platform     TEXT,
    arch         TEXT,
    cwd          TEXT,
    project_id   TEXT,
    argv         TEXT,
    started_at   TEXT,
    ended_at     TEXT,
    last_heartbeat_at TEXT,
    status       TEXT,
    exit_code    INTEGER,
    alive        INTEGER DEFAULT 0,
    log_bytes    INTEGER,
    updated_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_heartbeat ON runs(last_heartbeat_at);
CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status);

-- 本机已安装 / 已加载模型（只读探针采集，不触发任何加载动作）
CREATE TABLE IF NOT EXISTS models_installed (
    model_key    TEXT PRIMARY KEY,
    name         TEXT,
    provider     TEXT,
    size_bytes   INTEGER,
    family       TEXT,
    parameters   TEXT,
    quantization TEXT,
    ctx_len      INTEGER,
    loaded       INTEGER DEFAULT 0,
    keep_alive   TEXT,
    processor    TEXT,
    first_seen   TEXT,
    last_seen    TEXT,
    updated_at   TEXT
);

-- 用量与成本台账（按 cli × model × 任务类型聚合）
CREATE TABLE IF NOT EXISTS model_usage (
    usage_key   TEXT PRIMARY KEY,
    cli         TEXT,
    model       TEXT,
    provider    TEXT,
    task        TEXT,
    source      TEXT,
    calls       INTEGER DEFAULT 0,
    in_tok      INTEGER DEFAULT 0,
    out_tok     INTEGER DEFAULT 0,
    cache_read  INTEGER DEFAULT 0,
    cache_write INTEGER DEFAULT 0,
    cost        REAL,
    first_ts    TEXT,
    last_ts     TEXT,
    updated_at  TEXT
);
"""

# ── 列清单（唯一真源）───────────────────────────────────────────────────────
# 建表 DDL 里写死类型与默认值，本清单负责另外两件事：
#   1. `ensure_columns` 差量补列——老库就地升级到当前口径，不丢已有数据；
#   2. `_known_columns` 过滤——适配器多给的键不会让整轮采集炸在 SQL 上。
# 两者必须一致，tests/test_store_schema.py 逐表断言（漏一列就会红）。
SCHEMA_COLUMNS: dict[str, tuple[str, tuple[str, ...]]] = {
    "ingest_state": ("source_ref", (
        "source_ref", "cli", "fingerprint", "ingested_at", "records",
    )),
    "sessions": ("session_key", (
        "session_key", "cli", "source_ref", "project", "cwd", "branch", "model",
        "started_at", "ended_at", "status", "archived", "title", "message_count",
        "tool_call_count", "api_call_count", "input_tokens", "output_tokens",
        "cache_read_tokens", "reasoning_tokens", "cost_usd", "compression_count",
        "data_completeness", "ingested_at",
        # —— 事件流源（segments）补齐的维度 ——
        "provider", "last_event_at", "session_id", "run_id", "permission_mode",
        "cli_version", "ctx_len", "prompt_summary", "output_summary",
        "tool_trace", "n_turns", "n_loops", "n_tool_err", "n_model_fail",
        "n_permission", "n_human_permission", "duration_ms", "is_subagent",
        "restored", "first_seen_at", "updated_at",
    )),
    "tasks": ("task_id", (
        "task_id", "session_key", "session_id", "cli", "seq", "instruction_digest",
        "instruction_head", "started_at", "ended_at", "duration_ms", "status",
        "error_type", "error_fingerprint", "needs_human", "input_tokens",
        "output_tokens", "tool_count", "model_count", "error_count",
        "continuation_count", "archived",
        # —— 八态状态机与事件流补齐的维度 ——
        "run_id", "turn_id", "origin", "project", "model", "provider", "title",
        "status_reason", "source_status", "error_detail", "detail", "queued_at",
        "loop_count", "num_turns", "is_subagent", "permission_mode",
        "human_wait_ms", "tokens_before_compact", "exit_code",
        "tool_error_count", "model_error_count", "cache_read_tokens",
        "cache_write_tokens", "outcome_summary", "task_type", "prompt_profile",
        "updated_at",
    )),
    "tool_calls": ("call_id", (
        "call_id", "task_id", "session_key", "cli", "tool_name", "tool_kind",
        "call_ref", "input_digest", "input_head", "output_digest", "exit_code",
        "duration_ms", "is_error", "error_type", "ts",
        # —— 工具浪费点与人工审批维度 ——
        "finished_at", "status", "aborted", "input_bytes", "output_chars",
        "output_bytes", "err_text", "repeat_seq", "repeat_count", "repeat_key",
        "related_to_outcome", "cwd", "shell_type", "permission_source",
        "allowed", "human_wait_ms", "is_mcp", "updated_at",
    )),
    "model_calls": ("call_id", (
        "call_id", "task_id", "session_key", "cli", "provider", "model",
        "endpoint_kind", "ts", "duration_ms", "input_tokens", "output_tokens",
        "context_window", "max_output", "finish_reason", "http_status",
        "error_type", "api_calls", "estimated",
        # —— 重试 / 归因 / 缓存维度 ——
        "finished_at", "request_id", "request_index", "attempt", "max_attempts",
        "retryable", "will_retry", "error_kind", "error_code", "error_message",
        "error_chain", "aborted", "empty_body", "truncated", "attribution",
        "cache_read", "cache_write", "endpoint", "remote",
        "request_message_count", "tool_schema_count", "stop_reason", "updated_at",
    )),
    "issues": ("fingerprint", (
        "issue_id", "category", "severity", "fingerprint", "title", "cli",
        "occurrences", "first_seen", "last_seen", "impact", "repro",
        "suggestion", "priority", "evidence_refs",
        "subtype", "detail", "affected_tasks", "affected_sessions",
        "affected_clis", "project", "status", "updated_at",
    )),
    "lessons": ("lesson_id", (
        "lesson_id", "kind", "pattern", "recommended_cli", "recommended_model",
        "tools", "prompt_strategy", "isolation", "timeout", "gate", "evidence",
        "confidence", "status", "created_at",
        "scope", "title", "body", "evidence_tasks", "source", "source_digest",
        "sample_size", "metrics_json", "approved_at", "rejected_at", "updated_at",
    )),
    "reports": ("report_id", (
        "report_id", "kind", "generated_at", "window_start", "window_end",
        "path", "summary_json",
    )),
    "events": ("event_key", (
        "event_key", "cli", "session_key", "task_id", "ts", "level", "type",
        "turn_id", "loop_id", "request_id", "call_ref", "text", "detail",
        "schema_version", "event_id", "updated_at",
    )),
    "runs": ("run_id", (
        "run_id", "cli", "pid", "ppid", "process_role", "cli_version",
        "node_version", "platform", "arch", "cwd", "project_id", "argv",
        "started_at", "ended_at", "last_heartbeat_at", "status", "exit_code",
        "alive", "log_bytes", "updated_at",
    )),
    "models_installed": ("model_key", (
        "model_key", "name", "provider", "size_bytes", "family", "parameters",
        "quantization", "ctx_len", "loaded", "keep_alive", "processor",
        "first_seen", "last_seen", "updated_at",
    )),
    "model_usage": ("usage_key", (
        "usage_key", "cli", "model", "provider", "task", "source", "calls",
        "in_tok", "out_tok", "cache_read", "cache_write", "cost", "first_ts",
        "last_ts", "updated_at",
    )),
}

# SCHEMA 拆成「表」与「索引」两段：init_db 需要在其间插入 ensure_columns，
# 老库才能补完列再建引用新列的索引。索引行都在 SCHEMA 里独立成行，按行切即可。
_IDX_RE = re.compile(r"^\s*CREATE\s+INDEX\b", re.I)
_SCHEMA_INDEXES = "\n".join(l for l in SCHEMA.splitlines() if _IDX_RE.match(l))
_SCHEMA_TABLES = "\n".join(l for l in SCHEMA.splitlines() if not _IDX_RE.match(l))


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    """打开（必要时创建）看板库。"""
    path = Path(db_path) if db_path else DEFAULT_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def connect_readonly(db_path: Path | str) -> sqlite3.Connection:
    """以只读 URI（mode=ro）打开**已存在**的看板库，绝不创建、绝不写。

    观察层（Web/报告/统计）的专用连接：SQLite 在 ro 模式下拒一切写操作，INSERT/UPDATE
    直接抛 OperationalError——即使某段代码误图改库，也会被驱动层挡下，而不是静默污染
    事实。文件不存在时抛 FileNotFoundError（而不是像 connect 那样顺手建库），把「看板
    还没采集过」如实反馈给调用方，避免误建一个空库掩盖采集失败。
    """
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"board db not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_columns(conn: sqlite3.Connection) -> list[str]:
    """差量补列：把已存在的表升级到 SCHEMA_COLUMNS，返回新增的 `表.列`。"""
    added: list[str] = []
    for table, (_pk, columns) in SCHEMA_COLUMNS.items():
        have = {r["name"] for r in conn.execute(f'PRAGMA table_info("{table}")')}
        if not have:
            continue
        for col in columns:
            if col not in have:
                conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{col}"')
                added.append(f"{table}.{col}")
    return added


def init_db(conn: sqlite3.Connection) -> None:
    # 老库升级的顺序敏感：SCHEMA 里索引引用新列（如 tool_calls.repeat_count），
    # 必须先建表、差量补列，再建索引，否则 executescript 整体炸掉、采集被锁死
    conn.executescript(_SCHEMA_TABLES)
    ensure_columns(conn)
    conn.executescript(_SCHEMA_INDEXES)
    conn.commit()


def _known_columns(table: str, row: dict) -> list[str]:
    """只写清单里登记过的列：适配器多给的键不会让整轮采集炸在 SQL 上。"""
    spec = SCHEMA_COLUMNS.get(table)
    if spec is None:
        return list(row.keys())
    known = set(spec[1])
    return [c for c in row if c in known]


def _upsert(conn: sqlite3.Connection, table: str, row: dict, pk: str = "rowid") -> None:
    cols = _known_columns(table, row)
    if not cols:
        return
    placeholders = ",".join("?" for _ in cols)
    collist = ",".join(cols)
    updates = ",".join(f"{c}=excluded.{c}" for c in cols if c != pk)
    sql = (f"INSERT OR REPLACE INTO {table} ({collist}) VALUES ({placeholders})"
           + (f" ON CONFLICT({pk}) DO UPDATE SET {updates}" if updates else ""))
    conn.execute(sql, [row[c] for c in cols])


def upsert_session(conn: sqlite3.Connection, row: dict) -> None:
    _upsert(conn, "sessions", row, pk="session_key")


def upsert_task(conn: sqlite3.Connection, row: dict) -> None:
    _upsert(conn, "tasks", row, pk="task_id")


def upsert_tool_call(conn: sqlite3.Connection, row: dict) -> None:
    _upsert(conn, "tool_calls", row, pk="call_id")


def upsert_model_call(conn: sqlite3.Connection, row: dict) -> None:
    _upsert(conn, "model_calls", row, pk="call_id")


def upsert_issue(conn: sqlite3.Connection, row: dict) -> None:
    _upsert(conn, "issues", row, pk="fingerprint")


def upsert_lesson(conn: sqlite3.Connection, row: dict) -> None:
    _upsert(conn, "lessons", row, pk="lesson_id")


def insert_report(conn: sqlite3.Connection, row: dict) -> None:
    _upsert(conn, "reports", row, pk="report_id")


def upsert_event(conn: sqlite3.Connection, row: dict) -> None:
    _upsert(conn, "events", row, pk="event_key")


def upsert(conn: sqlite3.Connection, table: str, row: dict) -> int:
    """按登记的主键幂等写入任意表；主键缺失则跳过（返回写入行数）。"""
    spec = SCHEMA_COLUMNS.get(table)
    if spec is None:
        raise KeyError(f"unknown table: {table}")
    pk = spec[0]
    if row.get(pk) in (None, ""):
        return 0
    _upsert(conn, table, row, pk=pk)
    return 1


# 重采时按会话清旧行的表：都以 session_key 归属，且行内容完全由该会话的源决定。
# runs/issues/lessons/sessions 不在列——run 是进程生命周期、issue 是跨会话模式、
# sessions 行本身会被新 doc 覆盖，都不是「本轮少产了几行」需要回收的对象。
_PRUNE_TABLES = ("tasks", "events", "tool_calls", "model_calls")


def prune_session(conn: sqlite3.Connection, session_key: str) -> int:
    """删掉某个会话的派生行，返回删除总数；供重采前腾位置。

    本库的写入路径只有 upsert：适配器修正后，同一个 session_key 若少产或不产
    任务，旧行既不会被覆盖也不会消失，会继续留在失败分母里——修了适配器却看不到
    指标变化，就是这个原因。因此重采必须显式选择替换语义，而不是默认幂等追加。

    只在「本轮真的从源里读到了这个会话」时调用；源里查不到的会话一律不动，
    否则一次解析失败（或一个被截断的 glob）就能抹掉历史。
    """
    total = 0
    for table in _PRUNE_TABLES:
        cur = conn.execute(f"delete from {table} where session_key=?", (session_key,))
        total += max(cur.rowcount, 0)
    return total


def mark_ingested(conn: sqlite3.Connection, source_ref: str, cli: str,
                  fingerprint: str, records: int) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO ingest_state (source_ref, cli, fingerprint, "
        "ingested_at, records) VALUES (?,?,?,?,?)",
        (source_ref, cli, fingerprint, now_iso(), records))


def already_ingested(conn: sqlite3.Connection, source_ref: str, fingerprint: str) -> bool:
    """源文件指纹没变就跳过（增量采集的核心判断）。"""
    row = conn.execute("SELECT fingerprint FROM ingest_state WHERE source_ref=?",
                       (source_ref,)).fetchone()
    return bool(row) and row[0] == fingerprint


def fetch_all(conn: sqlite3.Connection, sql: str,
              params: Iterable[Any] = ()) -> list[dict]:
    cur = conn.execute(sql, tuple(params))
    return [dict(r) for r in cur.fetchall()]


def fetch_one(conn: sqlite3.Connection, sql: str,
              params: Iterable[Any] = ()) -> dict | None:
    row = conn.execute(sql, tuple(params)).fetchone()
    return dict(row) if row is not None else None


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """各表行数（采集水位与看板自检用）。"""
    out: dict[str, int] = {}
    for table in SCHEMA_COLUMNS:
        try:
            out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        except sqlite3.Error:
            out[table] = 0
    return out