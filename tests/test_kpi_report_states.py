"""KPI/报告对八态口径的消费面测试：states.py 的分析出口必须真接到看板链路。

钉住三件事：
1. kpi 的成功率/失败率分母只算终态（与 states.rollup 同口径）——把排队中/运行中
   这些在制品算进分母，成功率会随队列长度漂移；
2. quota_limited / interrupted 是终态失败，不得掉出失败统计与失败 TopN；
3. 报告的 build_summary/markdown 带八态汇总、排队卡口、重复调用浪费点，
   events 表可导出 CSV。

跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_kpi_report_states.py -q
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import states
from hermes_board.kpi import kpi
from hermes_board.report import build_summary, to_csv, to_markdown
from hermes_board.store import connect, fetch_all, init_db, upsert, upsert_task, upsert_tool_call

T0 = "2026-11-01T10:00:00Z"


def _db(tmp_path):
    conn = connect(tmp_path / "board.db")
    init_db(conn)
    return conn


def _seed(conn):
    """5 个任务：1 成功、1 failed(missing_dependency)、1 quota_limited、
    1 interrupted、1 queued（在制品不该进分母）。"""
    seed = [
        ("t-ok", "success", ""),
        ("t-fail", "failed", "missing_dependency"),
        ("t-quota", "quota_limited", "quota_limited"),
        ("t-int", "interrupted", ""),
        ("t-queue", "queued", ""),
    ]
    for tid, status, etype in seed:
        upsert_task(conn, {"task_id": tid, "cli": "qoder-cn", "status": status,
                           "error_type": etype, "started_at": T0})
    # 重复调用组 + 待导出的一条过程事件
    for i in range(3):
        upsert_tool_call(conn, {"call_id": f"c{i}", "task_id": "t-fail",
                                "cli": "qoder-cn", "tool_name": "Bash",
                                "input_digest": "same", "ts": T0, "input_head": "mvn package"})
    upsert(conn, "events", {"event_key": "e1", "cli": "qoder-cn",
                            "session_key": "qoder-cn:s1", "task_id": "t-fail",
                            "ts": T0, "level": "error", "type": "turn.finished",
                            "text": "reason=error"})
    conn.commit()


def test_kpi_rate_denominator_is_terminal_only(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    ks = kpi(conn)
    assert ks["tasks"] == 5
    assert ks["terminal"] == 4          # queued 不在分母
    assert ks["success_rate"] == 0.25   # 1/4，不是 1/5
    conn.close()


def test_quota_and_interrupted_count_as_failures(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    ks = kpi(conn)
    assert ks["failed"] == 3            # failed + quota_limited + interrupted
    top = {r["error_type"]: r["n"] for r in ks["failure_top"]}
    assert top.get("missing_dependency") == 1
    assert top.get("quota_limited") == 1
    conn.close()


def test_report_surfaces_states_outputs(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    states.reconcile(conn)          # 打标只在 analyze/refresh 侧发生
    summary = build_summary(conn)
    assert "states" in summary
    assert summary["states"]["rollup"]["by_status"]["queued"] == 1
    md = to_markdown(summary)
    assert "九态汇总" in md
    assert "排队中" in md
    # events 是证据链表，导出口径要与其它表一致
    csv_text = to_csv(conn, "events")
    assert csv_text.startswith("event_key,")
    assert "turn.finished" in csv_text
    conn.close()


def test_build_summary_is_read_only(tmp_path):
    """Web 每 30s 轮询 /api/summary → build_summary。server 的只读契约要求
    这条路径绝不写库：未打标的重复调用，build_summary 只读不能替它打标。"""
    conn = _db(tmp_path)
    _seed(conn)
    # 故意不调 reconcile：tool_calls 的 repeat_count 应仍为 0/NULL
    before = fetch_all(conn, "SELECT call_id, repeat_count FROM tool_calls ORDER BY call_id")
    build_summary(conn)
    after = fetch_all(conn, "SELECT call_id, repeat_count FROM tool_calls ORDER BY call_id")
    assert [(r["call_id"], r["repeat_count"]) for r in before] == \
           [(r["call_id"], r["repeat_count"]) for r in after], \
        "build_summary 写了库，破坏 Web 只读契约"
    conn.close()


def test_rollup_flows_into_kpi_status_view(tmp_path):
    """kpi 与 rollup 的终态集合必须同源（errors.TERMINAL_STATUSES），
    否则两处对「成功率」的定义会再次分叉。"""
    from hermes_board import errors
    conn = _db(tmp_path)
    _seed(conn)
    ks = kpi(conn)
    assert ks["terminal"] == fetch_all(
        conn, f"SELECT COUNT(*) n FROM tasks WHERE status IN "
              f"{errors.TERMINAL_SQL}")[0]["n"]
    conn.close()


def test_recurring_failures_flags_unresolved_work_item(tmp_path):
    """同一 instruction_digest 反复失败 = 同类 bug 复发 / 教训没沉淀（README 核心命题）。
    只有失败 ≥2 次的工作项才算复发；失败过但最终成功 = 已自愈，排序靠后。"""
    conn = _db(tmp_path)
    for i, st in enumerate(["failed", "failed", "success"]):
        upsert_task(conn, {"task_id": f"h{i}", "cli": "qoder-cn", "status": st,
                           "error_type": "missing_dependency" if st == "failed" else "",
                           "instruction_digest": "digest-healed",
                           "instruction_head": "修构建", "started_at": T0})
    for i in range(2):
        upsert_task(conn, {"task_id": f"b{i}", "cli": "qoder-cn", "status": "failed",
                           "error_type": "timeout",
                           "instruction_digest": "digest-broken",
                           "instruction_head": "部署上线", "started_at": T0})
    # 只失败一次的独立工作项不该进复发榜
    upsert_task(conn, {"task_id": "solo", "cli": "qoder-cn", "status": "failed",
                       "error_type": "timeout", "instruction_digest": "digest-solo",
                       "instruction_head": "一次性", "started_at": T0})
    conn.commit()

    rows = states.recurring_failures(conn)
    by = {r["instruction_digest"]: r for r in rows}
    assert set(by) == {"digest-healed", "digest-broken"}
    assert by["digest-healed"]["fails"] == 2 and by["digest-healed"]["oks"] == 1
    assert by["digest-healed"]["resolved"] == 1
    assert by["digest-broken"]["fails"] == 2 and by["digest-broken"]["resolved"] == 0
    # 未解决的排在已自愈的前面
    assert rows[0]["instruction_digest"] == "digest-broken"
    assert "timeout" in (rows[0]["error_types"] or "")
    conn.close()


def test_recurring_failures_surfaces_in_report(tmp_path):
    """复发榜要接进看板链路，否则只是库里一个没人查的函数。"""
    conn = _db(tmp_path)
    for i in range(2):
        upsert_task(conn, {"task_id": f"r{i}", "cli": "qoder-cn", "status": "failed",
                           "error_type": "auth_failed", "project": "proj-x",
                           "instruction_digest": "digest-broken",
                           "instruction_head": "刷新凭据", "started_at": T0})
    conn.commit()
    summary = build_summary(conn)
    rec = summary["states"]["recurring_failures"]
    assert rec and rec[0]["instruction_digest"] == "digest-broken"
    md = to_markdown(summary)
    assert "同类复发" in md
    conn.close()

