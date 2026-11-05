"""落库层契约测试：DDL 与 SCHEMA_COLUMNS 必须逐表一致，老库能就地升级。

为什么这组断言值得单开一个文件
    `store.SCHEMA`（带类型的建表 DDL）与 `store.SCHEMA_COLUMNS`（迁移/过滤用的列清单）
    是同一份 schema 的两种表达。两者一旦漂移，症状很难看：新库缺列 → 采集写入直接
    OperationalError；老库缺列 → `ensure_columns` 补出无类型亲和度的列；索引引用不存在的
    列 → `init_db` 整个炸掉。这里把「一致」钉成用例，漂移即红。

跑法：cd 工程根 && python3 -m pytest tests/test_store_schema.py -q
"""
from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import errors, store

# 一个「很旧」的库：列远少于当前口径，用来验证差量补列不丢数据。
LEGACY_SESSIONS = """
CREATE TABLE sessions (
    session_key   TEXT PRIMARY KEY,
    cli           TEXT,
    source_ref    TEXT,
    project       TEXT,
    model         TEXT,
    started_at    TEXT,
    status        TEXT,
    message_count INTEGER DEFAULT 0,
    ingested_at   TEXT
);
"""


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [r["name"] for r in conn.execute(f'PRAGMA table_info("{table}")')]


def test_fresh_db_matches_schema_columns(tmp_path):
    """新库建出来后，每张表的列集合与登记的冲突键都必须对得上。"""
    conn = store.connect(tmp_path / "fresh.db")
    store.init_db(conn)
    for table, (pk, columns) in store.SCHEMA_COLUMNS.items():
        have = _columns(conn, table)
        assert have, f"{table} 未建表"
        assert set(have) == set(columns), (
            f"{table} DDL 与 SCHEMA_COLUMNS 漂移："
            f"仅 DDL 有={sorted(set(have) - set(columns))} "
            f"仅清单有={sorted(set(columns) - set(have))}")
        # pk 是 upsert 的 ON CONFLICT 目标，不要求是 DDL 的 PRIMARY KEY：
        # issues 的行标识是 issue_id，去重键却是 fingerprint（issue_id = f"iss-{fp}"，
        # 两者一一对应），DDL 里 fingerprint 带 UNIQUE 所以 ON CONFLICT 合法。
        assert pk in have, f"{table} 冲突键 {pk} 不在列里"
    conn.close()


def test_upsert_is_idempotent_for_every_registered_table(tmp_path):
    """逐表实测幂等：同一冲突键写两次只留一行，且后写的值生效。

    这是比「pk 必须是首列」更硬的断言——它直接验证 `ON CONFLICT(pk)` 在每张表上都
    合法且真的去重。任何一张表漏了 UNIQUE 约束，这里就会红（写成两行）。
    """
    conn = store.connect(tmp_path / "idem.db")
    store.init_db(conn)
    for table, (pk, columns) in store.SCHEMA_COLUMNS.items():
        probe = next((c for c in columns if c != pk), None)
        first = {pk: "k-probe"}
        second = {pk: "k-probe"}
        if probe:
            first[probe] = "v1"
            second[probe] = "v2"
        assert store.upsert(conn, table, first) == 1, f"{table} 首次写入失败"
        assert store.upsert(conn, table, second) == 1, f"{table} 二次写入失败"
        n = store.table_counts(conn)[table]
        assert n == 1, f"{table} 不幂等：同 {pk} 写出了 {n} 行"
        if probe:
            got = store.fetch_one(conn, f'SELECT "{probe}" v FROM {table} WHERE "{pk}"=?',
                                  ("k-probe",))
            assert got["v"] == "v2", f"{table} 重复写入没有覆盖旧值"
        conn.execute(f'DELETE FROM {table} WHERE "{pk}"=?', ("k-probe",))
    conn.commit()
    assert all(v == 0 for v in store.table_counts(conn).values())
    conn.close()


def test_ensure_columns_is_noop_on_fresh_db(tmp_path):
    """DDL 已经建全时，迁移不该再补任何列——补了说明两处不一致。"""
    conn = store.connect(tmp_path / "fresh.db")
    store.init_db(conn)
    assert store.ensure_columns(conn) == []
    conn.close()


def test_init_db_is_idempotent(tmp_path):
    """同一库反复 init 不应报错，也不应改变列集合。"""
    path = tmp_path / "twice.db"
    conn = store.connect(path)
    store.init_db(conn)
    before = {t: sorted(_columns(conn, t)) for t in store.SCHEMA_COLUMNS}
    conn.close()
    conn = store.connect(path)
    store.init_db(conn)
    store.init_db(conn)
    assert before == {t: sorted(_columns(conn, t)) for t in store.SCHEMA_COLUMNS}
    conn.close()


def test_legacy_db_upgrades_in_place_without_losing_rows(tmp_path):
    """老库就地升级：补齐缺失列，且已写入的行不丢、旧值不变。"""
    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript(LEGACY_SESSIONS)
    conn.execute("INSERT INTO sessions (session_key, cli, model, started_at, status)"
                 " VALUES ('legacy-1','codex','gpt-5','2026-01-01T00:00:00','success')")
    conn.commit()
    conn.close()

    conn = store.connect(path)
    store.init_db(conn)
    added = store.ensure_columns(conn)
    cols = _columns(conn, "sessions")
    assert "provider" in cols and "last_event_at" in cols  # 事件流源新维度
    assert "tool_call_count" in cols                        # 连老 DDL 缺的列也补上
    assert not added                                        # init_db 里已经补过

    row = store.fetch_one(conn, "SELECT * FROM sessions WHERE session_key='legacy-1'")
    assert row is not None, "升级把已有数据弄丢了"
    assert row["cli"] == "codex" and row["model"] == "gpt-5" and row["status"] == "success"
    assert row["provider"] is None  # 新列对老行为 NULL，不是空串也不是 0
    conn.close()


def test_legacy_db_with_old_tool_calls_table_upgrades_in_place(tmp_path):
    """老库的 tool_calls 没有 repeat_count 等新列：init_db 必须「先建表 → 补列 →
    再建索引」。顺序颠倒时 CREATE INDEX ... ON tool_calls(repeat_count) 抢在补列前，
    老库直接 OperationalError，看门狗/采集全被锁死（2026-11-04 实测炸于真库）。"""
    path = tmp_path / "legacy2.db"
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.executescript("""
    CREATE TABLE tool_calls (
        call_id      TEXT PRIMARY KEY,
        task_id      TEXT,
        session_key  TEXT,
        cli          TEXT,
        tool_name    TEXT,
        tool_kind    TEXT,
        input_digest TEXT,
        input_head   TEXT,
        output_digest TEXT,
        exit_code    INTEGER,
        duration_ms  INTEGER,
        is_error     INTEGER DEFAULT 0,
        error_type   TEXT,
        ts           TEXT
    );
    """)
    conn.execute("INSERT INTO tool_calls (call_id, task_id, cli, tool_name, ts)"
                 " VALUES ('old-1','t1','codex','Bash','2026-01-01T00:00:00')")
    conn.commit()
    conn.close()

    conn = store.connect(path)
    store.init_db(conn)  # 修复前这一步抛 no such column: repeat_count
    cols = _columns(conn, "tool_calls")
    assert "repeat_count" in cols and "related_to_outcome" in cols
    row = store.fetch_one(conn, "SELECT * FROM tool_calls WHERE call_id='old-1'")
    assert row is not None and row["tool_name"] == "Bash"
    # 索引补齐后，状态收口层要真能写到这些列
    from hermes_board import states
    states.mark_repeats(conn)
    conn.close()


def test_schema_split_tables_indexes_is_complete():
    """SCHEMA 拆两段供 init_db 排序用：拆漏一条索引 = 查询悄悄退化成全表扫。"""
    assert "CREATE INDEX" not in store._SCHEMA_TABLES
    ddl_idx = len(re.findall(r"^\s*CREATE\s+INDEX", store.SCHEMA, re.M | re.I))
    split_idx = len(re.findall(r"^\s*CREATE\s+INDEX", store._SCHEMA_INDEXES, re.M | re.I))
    assert ddl_idx == split_idx > 0
    assert set(store._SCHEMA_TABLES) | set(store._SCHEMA_INDEXES) <= set(store.SCHEMA)


def test_upsert_skips_missing_pk_and_ignores_unknown_columns(tmp_path):
    """通用 upsert：主键缺失即跳过；适配器多给的键不会把整轮采集炸在 SQL 上。"""
    conn = store.connect(tmp_path / "u.db")
    store.init_db(conn)
    assert store.upsert(conn, "events", {"cli": "codex", "type": "x"}) == 0
    assert store.upsert(conn, "events", {"event_key": "", "cli": "codex"}) == 0
    assert store.table_counts(conn)["events"] == 0

    assert store.upsert(conn, "events", {
        "event_key": "e1", "cli": "codex", "type": "error", "text": "boom",
        "not_a_real_column": "should be dropped"}) == 1
    row = store.fetch_one(conn, "SELECT * FROM events WHERE event_key='e1'")
    assert row["type"] == "error" and row["text"] == "boom"

    # 同主键再写 = 覆盖，不产生第二行
    store.upsert(conn, "events", {"event_key": "e1", "cli": "codex", "type": "warn"})
    assert store.table_counts(conn)["events"] == 1
    assert store.fetch_one(conn, "SELECT type FROM events WHERE event_key='e1'")["type"] == "warn"
    conn.close()


def test_upsert_rejects_unknown_table(tmp_path):
    conn = store.connect(tmp_path / "u.db")
    store.init_db(conn)
    try:
        store.upsert(conn, "no_such_table", {"x": 1})
        raise AssertionError("未登记的表名应当直接报错")
    except KeyError:
        pass
    conn.close()


def test_table_counts_covers_every_registered_table(tmp_path):
    conn = store.connect(tmp_path / "c.db")
    store.init_db(conn)
    counts = store.table_counts(conn)
    assert set(counts) == set(store.SCHEMA_COLUMNS)
    assert all(v == 0 for v in counts.values())
    conn.close()


# ── 错误归因：全仓唯一真源 ──────────────────────────────────────────


def test_classify_error_prefers_hard_model_signals():
    """配额/认证这类硬信号优先于形态类判定，避免同一条 429 两处叫法不同。"""
    cases = {
        "429 Too Many Requests": "quota_limited",
        "insufficient_quota": "quota_limited",
        "overloaded, please retry": "quota_limited",
        "401 Unauthorized": "auth_failed",
        "invalid api key": "auth_failed",
        "token expired": "auth_failed",
        "model 'x' not found": "model_unavailable",
        "503 Service Unavailable": "model_unavailable",
        "context length exceeded": "context_overflow",
        "prompt is too long": "context_overflow",
        "request timed out": "timeout",
        "ECONNRESET": "timeout",
        "NetworkAttemptError": "transport_error",
        "connection refused": "transport_error",
        "EmptyAssistantCompletion": "empty_response",
        "finish_reason=length": "truncated_output",
        "ENOENT: no such file": "path_error",
        "ModuleNotFoundError: numpy": "missing_dependency",
        "CUDA error: out of memory": "gpu_oom",
        "Security: Blocked by policy": "security_block",
        "permission denied": "tool_denied",
    }
    for text, want in cases.items():
        assert errors.classify_error(text) == want, f"{text!r} 归因错了"


def test_classify_error_falls_back_to_status_code():
    """文本判不出时按 HTTP 码兜底；5xx 未登记的算模型不可用；判不出返回空串。"""
    assert errors.classify_error("", 429) == "quota_limited"
    assert errors.classify_error(None, 403) == "auth_failed"
    assert errors.classify_error(None, 599) == "model_unavailable"
    assert errors.classify_error("something odd", None) == ""
    assert errors.classify_error(None, "not-a-code") == ""
    assert errors.classify_error() == ""


def test_every_error_kind_has_a_label():
    kinds = {k for k, _ in errors.ERROR_KINDS}
    assert kinds == set(errors.KIND_LABEL), "有归因类别缺中文标签"
    assert set(errors._STATUS_KIND.values()) <= kinds, "状态码映射指向了不存在的类别"


# ── 九态状态机口径 ──────────────────────────────────────────────────


def test_task_statuses_are_the_nine_board_states():
    """看板对外承诺的九个状态（需求口径），多一个少一个都算口径变更。"""
    assert errors.TASK_STATUSES == (
        "queued", "running", "awaiting_human", "success",
        "failed", "interrupted", "timeout", "quota_limited", "denied")
    assert len(errors.TASK_STATUSES) == 9


def test_terminal_statuses_are_a_subset_and_sql_matches():
    assert set(errors.TERMINAL_STATUSES) <= set(errors.TASK_STATUSES)
    assert not (set(errors.TERMINAL_STATUSES) & {"queued", "running", "awaiting_human"})
    # denied 是人已明确拒绝的终态，必须进分母；awaiting_human 是活跃态，不进
    assert "denied" in errors.TERMINAL_STATUSES
    assert "awaiting_human" not in errors.TERMINAL_STATUSES
    assert len(errors.TERMINAL_STATUSES) == 6
    # TERMINAL_SQL 是手写字符串，必须和 TERMINAL_STATUSES 同源，否则状态机会漏判终态
    listed = set(errors.TERMINAL_SQL.strip("()").replace("'", "").split(","))
    assert listed == set(errors.TERMINAL_STATUSES)


def test_status_label_covers_all_states_plus_unknown():
    assert set(errors.STATUS_LABEL) == set(errors.TASK_STATUSES) | {"unknown"}
    assert all(v for v in errors.STATUS_LABEL.values())


def test_error_kinds_map_onto_the_seven_issue_categories():
    """细类归因（errors）与七类问题域（issues）必须同口径，否则同一错误两处分类打架。"""
    from hermes_board.issues import CATALOG_KEYS

    kinds = {k for k, _ in errors.ERROR_KINDS}
    assert kinds == set(errors.KIND_CATEGORY), "有归因类别没登记七类映射"
    assert set(errors.KIND_CATEGORY.values()) <= set(CATALOG_KEYS)
    assert errors.UNKNOWN_CATEGORY in CATALOG_KEYS
    # 未登记的归因名走兜底，不许抛
    assert errors.category_of("something_new") == errors.UNKNOWN_CATEGORY
    assert errors.category_of("") == errors.UNKNOWN_CATEGORY


def test_every_attribution_rule_names_a_real_catalog_category():
    """issues 规则表里的类别写错一个字，那条问题就会落进看板不认识的桶。"""
    from hermes_board.issues import CATALOG_KEYS, _ATTRIBUTION

    assert {cat for cat, *_ in _ATTRIBUTION} <= set(CATALOG_KEYS)
    for _cat, pat, title, suggestion, priority in _ATTRIBUTION:
        assert title and suggestion, "问题条目缺标题或建议就等于没给出可执行动作"
        assert priority in ("low", "medium", "high")
        assert pat.pattern
