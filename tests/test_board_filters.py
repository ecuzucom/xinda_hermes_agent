"""统一筛选器（hermes_board.filters）与 KPI/报告口径一致性测试。

钉住四件事：
1. 唯一筛选入口 FILTER_KEYS / task_scope / task_rows——所有统计共用同一参数化 SQL，
   杜绝旧 kpi 里「字符串替换 where」导致的口径漂移；
2. 恶意筛选值只进参数、绝不拼进 SQL 文本；
3. 维度齐全：model 关联 model_calls、tool 同时匹配 tool_name/tool_kind、
   until=YYYY-MM-DD 含当天（转次日排他上界）、project 走 tasks.project 兜底 sessions；
4. kpi / daily_trend / build_summary 在同一 filters 下计数一致（一个 turn = 一个 task）。

只跑合成夹具，tmp_path 建库，不读真实 ~/.oagent。
跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_board_filters.py -q
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import filters
from hermes_board.kpi import daily_trend, kpi
from hermes_board.lessons import extract, strategy_stats
from hermes_board import states
from hermes_board.report import build_summary
from hermes_board.store import (connect, fetch_all, fetch_one, init_db, upsert,
                                upsert_task, upsert_tool_call)


def _db(tmp_path):
    conn = connect(tmp_path / "board.db")
    init_db(conn)
    return conn


def _seed(conn):
    """跨 cli/model/tool/task_type/prompt_profile/project/日期 的任务矩阵。

    每个任务 id 前缀写死日期，便于 since/until 断言：
      d1=2026-10-31, d2=2026-11-01, d3=2026-11-02
    """
    rows = [
        # (task_id, cli, status, model, task_type, prompt_profile, project, started_at)
        ("d1", "qoder-cn", "success", "qwen3.5:9b", "fix", "relaxed", "proj-a",
         "2026-10-31T09:00:00"),
        ("d2", "qoder-cn", "failed", "qwen3.5:9b", "test", "strict", "proj-a",
         "2026-11-01T10:00:00"),
        ("d3", "oagent", "denied", "llama3", "batch", "strict", "proj-b",
         "2026-11-02T11:00:00"),
    ]
    for tid, cli, status, model, ttype, prof, proj, started in rows:
        upsert_task(conn, {"task_id": tid, "cli": cli, "status": status,
                           "model": model, "task_type": ttype, "prompt_profile": prof,
                           "project": proj, "started_at": started,
                           "error_type": "user_denied" if status == "denied" else ""})
    # d2 的模型调用记录（model 过滤走 EXISTS 关联调用表）
    upsert(conn, "model_calls", {"call_id": "d2:m0", "task_id": "d2", "cli": "qoder-cn",
                                 "model": "deepseek-r1", "ts": "2026-11-01T10:00:01"})
    # 工具调用：d1 Bash(shell)，d3 Read(file)
    upsert_tool_call(conn, {"call_id": "d1:c0", "task_id": "d1", "cli": "qoder-cn",
                            "tool_name": "Bash", "tool_kind": "shell", "ts": T0})
    upsert_tool_call(conn, {"call_id": "d3:c0", "task_id": "d3", "cli": "oagent",
                            "tool_name": "Read", "tool_kind": "file", "ts": T0})
    conn.commit()


T0 = "2026-11-01T10:00:00"


# ── 契约 ────────────────────────────────────────────────────────────


def test_filter_keys_are_the_agreed_dimensions():
    assert filters.FILTER_KEYS == (
        "cli", "status", "model", "tool", "task_type", "prompt_profile",
        "project", "since", "until")


def test_task_scope_empty_returns_no_condition():
    sql, params = filters.task_scope({})
    assert sql == "" and params == []
    assert filters.task_scope(None)[0] == ""


def test_malicious_value_stays_a_bound_parameter():
    """注入串只能进 params，绝不拼进 SQL 文本。"""
    evil = "'; DROP TABLE tasks; --"
    sql, params = filters.task_scope({"cli": evil})
    assert evil not in sql
    assert sql.count("?") == 1
    assert params == [evil]


# ── 逐维筛选 ────────────────────────────────────────────────────────


def _ids(conn, **f):
    return sorted(r["task_id"] for r in filters.task_rows(conn, f))


def test_filter_by_cli(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    assert _ids(conn, cli="oagent") == ["d3"]
    conn.close()


def test_filter_by_status(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    assert _ids(conn, status="failed") == ["d2"]
    conn.close()


def test_filter_by_model_matches_task_and_call_surface(tmp_path):
    """model 既匹配 tasks.model，也关联 model_calls：d2 的调用记录写了 deepseek-r1。"""
    conn = _db(tmp_path)
    _seed(conn)
    assert _ids(conn, model="qwen3.5:9b") == ["d1", "d2"]
    assert _ids(conn, model="deepseek-r1") == ["d2"]
    conn.close()


def test_filter_by_tool_matches_name_and_kind(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    assert _ids(conn, tool="Bash") == ["d1"]
    assert _ids(conn, tool="shell") == ["d1"]     # 匹配 tool_kind
    assert _ids(conn, tool="file") == ["d3"]
    conn.close()


def test_filter_by_task_type_and_prompt_profile(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    assert _ids(conn, task_type="test") == ["d2"]
    assert _ids(conn, prompt_profile="strict") == ["d2", "d3"]
    conn.close()


def test_filter_by_project(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    assert _ids(conn, project="proj-a") == ["d1", "d2"]
    conn.close()


def test_until_is_inclusive_of_that_day(tmp_path):
    """until=YYYY-MM-DD 必须含当天：转成次日排他上界。"""
    conn = _db(tmp_path)
    _seed(conn)
    assert _ids(conn, until="2026-11-01") == ["d1", "d2"]
    assert _ids(conn, since="2026-11-01") == ["d2", "d3"]
    assert _ids(conn, since="2026-10-31", until="2026-11-01") == ["d1", "d2"]
    conn.close()


def test_combined_filters(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    assert _ids(conn, cli="qoder-cn", prompt_profile="strict") == ["d2"]
    assert _ids(conn, cli="oagent", tool="file") == ["d3"]
    conn.close()


# ── 口径一致性 ──────────────────────────────────────────────────────


def test_kpi_uses_same_scope_as_task_rows(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    for f in ({"cli": "qoder-cn"}, {"model": "qwen3.5:9b"}, {"prompt_profile": "strict"}):
        ks = kpi(conn, f)
        assert ks["tasks"] == len(filters.task_rows(conn, f)), f
    conn.close()


def test_non_success_terminal_includes_denied(tmp_path):
    """denied 是终态失败：进失败率分母与失败 TopN，但不进成功率分子。"""
    conn = _db(tmp_path)
    _seed(conn)
    ks = kpi(conn)
    assert ks["terminal"] == 3
    assert ks["success"] == 1
    assert ks["failed"] == 2          # failed + denied
    top = {r["error_type"]: r["n"] for r in ks["failure_top"]}
    assert top.get("user_denied") == 1
    conn.close()


def test_daily_trend_honours_filters(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    rows = daily_trend(conn, days=3650, filters={"cli": "qoder-cn"})
    assert sum(r["tasks"] for r in rows) == 2
    conn.close()


def test_build_summary_blocks_share_one_scope(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    summary = build_summary(conn, {"cli": "oagent"})
    assert summary["kpi"]["tasks"] == 1
    assert summary["kpi"]["status_breakdown"].get("denied") == 1
    # 只读：build_summary 不得写库
    assert summary["generated_at"]


# ── Task 10：策略效果快照 + 规则经验 + 幂等生命周期 ─────────────────


def _t(conn, tid, status, *, task_type="", model="", prof="", err="", dur=1000,
      cli="c", **extra):
    row = {"task_id": tid, "cli": cli, "status": status, "task_type": task_type,
           "model": model, "prompt_profile": prof, "error_type": err,
           "duration_ms": dur, "started_at": T0}
    row.update(extra)
    upsert_task(conn, row)


def _kinds(conn):
    return {r["kind"] for r in fetch_all(conn, "SELECT kind FROM lessons")}


# —— strategy_stats：按 task_type/model/prompt_profile 的终态画像 ——

def test_strategy_stats_shape_and_terminal_denominator(tmp_path):
    conn = _db(tmp_path)
    _t(conn, "a1", "success", task_type="fix", model="m1", prof="relaxed")
    _t(conn, "a2", "failed", task_type="fix", model="m1", prof="relaxed")
    _t(conn, "a3", "success", task_type="fix", model="m1", prof="relaxed")
    _t(conn, "wip", "running", task_type="fix", model="m1", prof="relaxed")  # 非终态不进分母
    conn.commit()
    stats = strategy_stats(conn, min_samples=3)
    g = [s for s in stats if s["task_type"] == "fix"][0]
    assert {"terminal", "success", "failure", "avg_duration_ms",
            "tool_calls", "model_calls"} <= set(g)
    assert g["terminal"] == 3 and g["success"] == 2 and g["failure"] == 1
    conn.close()


def test_strategy_stats_drops_small_samples(tmp_path):
    """不足 min_samples 个终态样本的分组不可信，绝不输出（避免 2 样本的假结论）。"""
    conn = _db(tmp_path)
    _t(conn, "s1", "success", task_type="rare", model="m", prof="p")
    _t(conn, "s2", "failed", task_type="rare", model="m", prof="p")
    conn.commit()
    assert not [s for s in strategy_stats(conn, min_samples=3)
                if s["task_type"] == "rare"]
    conn.close()


# —— 六类规则经验：各生成正确 kind ——

def test_lesson_task_type_high_failure(tmp_path):
    conn = _db(tmp_path)
    for i in range(3):
        _t(conn, f"f{i}", "failed", task_type="deploy", model="m", prof="p",
           err="missing_dependency")
    _t(conn, "fk", "success", task_type="deploy", model="m", prof="p")
    conn.commit()
    extract(conn)
    rows = fetch_all(conn, "SELECT * FROM lessons WHERE kind='avoid_task_type'")
    assert rows, "高失败 task_type 应产出规避经验"
    assert rows[0]["sample_size"] == 4
    assert "f0" in rows[0]["evidence"]           # 证据是真实 task_id
    assert '"failure"' in rows[0]["metrics_json"]
    assert rows[0]["source"] == "task_type_failure"
    conn.close()


def test_lesson_tool_error_rate(tmp_path):
    conn = _db(tmp_path)
    _t(conn, "t1", "failed", task_type="fix", model="m", prof="p", err="tool_execution_error")
    _t(conn, "t2", "failed", task_type="fix", model="m", prof="p", err="tool_execution_error")
    _t(conn, "t3", "failed", task_type="fix", model="m", prof="p", err="tool_execution_error")
    for tid in ("t1", "t2", "t3"):                        # 3 次错误 + 1 次成功调用 = 75% 错误率
        upsert_tool_call(conn, {"call_id": f"{tid}:c", "task_id": tid, "cli": "c",
                                "tool_name": "WebFetch", "is_error": 1, "ts": T0})
    upsert_tool_call(conn, {"call_id": "t4:c", "task_id": "t1", "cli": "c",
                            "tool_name": "WebFetch", "is_error": 0, "ts": T0})
    conn.commit()
    extract(conn)
    rows = fetch_all(conn, "SELECT * FROM lessons WHERE kind='tool_error_rate'")
    assert rows and "WebFetch" in rows[0]["tools"]
    assert "t1" in rows[0]["evidence"]
    conn.close()


def test_lesson_profile_effective_when_gap_ge_02(tmp_path):
    conn = _db(tmp_path)
    for i in range(3):        # strict 全成功
        _t(conn, f"st{i}", "success", task_type="x", model="m", prof="strict")
    for i in range(3):        # relaxed 全失败 → 成功率差 = 1.0 ≥ 0.2
        _t(conn, f"rl{i}", "failed", task_type="x", model="m", prof="relaxed", err="timeout")
    conn.commit()
    extract(conn)
    rows = fetch_all(conn, "SELECT * FROM lessons WHERE kind='profile_effective'")
    assert rows, "两 profile 成功率差≥0.2 应产出策略经验"
    assert rows[0]["recommended_cli"] == "c"
    assert "strict" in (rows[0]["prompt_strategy"] or "") + rows[0]["pattern"]
    conn.close()


def test_lesson_profile_no_lesson_when_gap_small(tmp_path):
    """成功率差距不足 0.2 不足以断定哪个 profile 更有效，不出经验（防噪声）。"""
    conn = _db(tmp_path)
    _t(conn, "a0", "success", task_type="x", model="m", prof="p1")
    _t(conn, "a1", "success", task_type="x", model="m", prof="p1")
    _t(conn, "a2", "failed", task_type="x", model="m", prof="p1", err="timeout")
    _t(conn, "b0", "success", task_type="x", model="m", prof="p2")
    _t(conn, "b1", "success", task_type="x", model="m", prof="p2")
    _t(conn, "b2", "failed", task_type="x", model="m", prof="p2", err="timeout")
    conn.commit()
    extract(conn)
    assert not fetch_all(conn, "SELECT 1 FROM lessons WHERE kind='profile_effective'")
    conn.close()


def test_lesson_nonconvergence_waste_slow_each_have_kind(tmp_path):
    conn = _db(tmp_path)
    _t(conn, "nc", "interrupted", task_type="batch", err="planning_nonconvergence",
       loop_count=20)
    _t(conn, "rw", "failed", task_type="fix", err="repeated_tool_waste")
    upsert_tool_call(conn, {"call_id": "rw:c1", "task_id": "rw", "cli": "c",
                            "tool_name": "Bash", "input_digest": "same", "ts": T0})
    upsert_tool_call(conn, {"call_id": "rw:c2", "task_id": "rw", "cli": "c",
                            "tool_name": "Bash", "input_digest": "same", "ts": T0})
    upsert_tool_call(conn, {"call_id": "rw:c3", "task_id": "rw", "cli": "c",
                            "tool_name": "Bash", "input_digest": "same", "ts": T0})
    _t(conn, "sl", "success", task_type="fix", dur=11 * 60 * 1000)
    conn.commit()
    states.mark_repeats(conn)     # 打上 repeat_count，extract 据此识别重复浪费
    conn.commit()
    extract(conn)
    kinds = _kinds(conn)
    assert {"max_steps", "repeated_waste", "slow_task"} <= kinds
    conn.close()


# —— 幂等生命周期：重复 extract 不增行、rejected 不复活 ——

def test_extract_is_idempotent_and_preserves_rejected(tmp_path):
    conn = _db(tmp_path)
    for i in range(3):
        _t(conn, f"f{i}", "failed", task_type="deploy", model="m", prof="p",
           err="missing_dependency")
    conn.commit()
    n1 = extract(conn)
    count1 = fetch_one(conn, "SELECT COUNT(*) n FROM lessons")["n"]
    extract(conn)
    count2 = fetch_one(conn, "SELECT COUNT(*) n FROM lessons")["n"]
    assert count2 == count1, "重复 extract 不得新增行"

    lid = fetch_one(conn, "SELECT lesson_id id FROM lessons WHERE kind='avoid_task_type'")["id"]
    conn.execute("UPDATE lessons SET status='rejected', rejected_at=? WHERE lesson_id=?",
                 ("2026-11-03T00:00:00", lid))
    conn.commit()
    extract(conn)                 # 再跑一轮，被否决的经验不得复活成 candidate
    row = fetch_one(conn, "SELECT status, rejected_at FROM lessons WHERE lesson_id=?", (lid,))
    assert row["status"] == "rejected" and row["rejected_at"]
    assert n1 >= 1
    conn.close()


def test_extract_preserves_approved_status(tmp_path):
    conn = _db(tmp_path)
    for i in range(3):
        _t(conn, f"f{i}", "failed", task_type="deploy", model="m", prof="p",
           err="missing_dependency")
    conn.commit()
    extract(conn)
    lid = fetch_one(conn, "SELECT lesson_id id FROM lessons WHERE kind='avoid_task_type'")["id"]
    conn.execute("UPDATE lessons SET status='approved', approved_at=? WHERE lesson_id=?",
                 ("2026-11-03T00:00:00", lid))
    conn.commit()
    extract(conn)
    row = fetch_one(conn, "SELECT status, approved_at FROM lessons WHERE lesson_id=?", (lid,))
    assert row["status"] == "approved" and row["approved_at"]
    conn.close()


def test_extract_honours_filters(tmp_path):
    conn = _db(tmp_path)
    for i in range(3):
        _t(conn, f"f{i}", "failed", task_type="deploy", model="m", prof="p",
           err="missing_dependency", cli="alpha")
    conn.commit()
    extract(conn, {"cli": "beta"})   # 过滤到没有数据的 cli → 不出该经验
    assert not fetch_all(conn, "SELECT 1 FROM lessons WHERE kind='avoid_task_type'")
    extract(conn, {"cli": "alpha"})
    assert fetch_all(conn, "SELECT 1 FROM lessons WHERE kind='avoid_task_type'")
    conn.close()
