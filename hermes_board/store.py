"""SQLite 落库层：建表、幂等写入、增量指纹。

落库原则：
- **幂等**：同一 `call_id` / `task_id` 重复写入覆盖，不产生重复行。
- **可增量**：`ingest_state` 记录每个源文件的指纹，未变化的文件直接跳过。
- **不落原文**：所有文本字段在写入前已脱敏截断（见 util.safe_text）。
"""
from __future__ import annotations

import os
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
    ingested_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_cli ON sessions(cli);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at);

CREATE TABLE IF NOT EXISTS tasks (
    task_id          TEXT PRIMARY KEY,
    session_key      TEXT,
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
    archived         INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_session ON tasks(session_key);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_started ON tasks(started_at);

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
    ts           TEXT
);
CREATE INDEX IF NOT EXISTS idx_tool_task ON tool_calls(task_id);
CREATE INDEX IF NOT EXISTS idx_tool_error ON tool_calls(is_error);
CREATE INDEX IF NOT EXISTS idx_tool_name ON tool_calls(tool_name);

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
    estimated     INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_model_task ON model_calls(task_id);
CREATE INDEX IF NOT EXISTS idx_model_name ON model_calls(model);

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
    evidence_refs TEXT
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
    created_at  TEXT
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
"""


def connect(db_path: Path | str | None = None) -> sqlite3.Connection:
    """打开（必要时创建）看板库。"""
    path = Path(db_path) if db_path else DEFAULT_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def _upsert(conn: sqlite3.Connection, table: str, row: dict, pk: str = "rowid") -> None:
    cols = list(row.keys())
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