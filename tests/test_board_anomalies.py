"""异常检测与僵死收口测试：states.reconcile_stale 判活 + states.anomalies 七类异常。

覆盖需求「识别异常模式」与「失败/超时/中断明确收口」两条主线：
1. reconcile_stale 联合 run.status/alive/last_heartbeat_at 判活：
   - 进程已退（run.finished → alive=0）→ 收口 interrupted；
   - 崩溃（alive=1 但心跳陈旧）→ 收口 interrupted；
   - 心跳新鲜（alive=1 且 last_heartbeat_at 近期）→ 保留 running；
   - awaiting_human 且进程消失 → 收口 interrupted；
   - queued 只在制品排队，绝不因僵死被改判（只进 stalled_queue）。
2. anomalies(conn, filters) 固定七个键，逐一给出证据：重复失败 / 重复浪费 /
   排队卡口 / 陈旧活动 / 高重试 / 不收敛 / 相对同 task_type 的慢离群。
3. 慢离群门槛：同 task_type 至少 3 个成功样本，且超过 max(10 分钟, 2×均值)。

跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_board_anomalies.py -q
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import states
from hermes_board.store import (connect, fetch_one, init_db, upsert, upsert_task,
                                upsert_tool_call)
from hermes_board.util import norm_ts

ANOMALY_KEYS = {"recurring_failures", "repeat_waste", "stalled_queue",
                "stale_active", "model_retry", "nonconvergence", "slow_outliers"}


def _db(tmp_path):
    conn = connect(tmp_path / "board.db")
    init_db(conn)
    return conn


def _status(conn, tid):
    return fetch_one(conn, "SELECT status FROM tasks WHERE task_id=?", (tid,))["status"]


def _old(minutes=360):
    return norm_ts(time.time() - minutes * 60)


# ── 僵死收口：run 联合判活 ──────────────────────────────────────────


def test_reconcile_stale_only_when_run_not_protective(tmp_path):
    conn = _db(tmp_path)
    old = _old()
    fresh = norm_ts(time.time() - 60)
    # 进程已退（alive=0）
    upsert_task(conn, {"task_id": "r-end", "cli": "c", "status": "running",
                       "started_at": old, "run_id": "run-end"})
    upsert(conn, "runs", {"run_id": "run-end", "cli": "c", "alive": 0})
    # 崩溃：alive=1 但心跳陈旧
    upsert_task(conn, {"task_id": "r-crash", "cli": "c", "status": "running",
                       "started_at": old, "run_id": "run-crash"})
    upsert(conn, "runs", {"run_id": "run-crash", "cli": "c", "alive": 1,
                          "last_heartbeat_at": old})
    # 心跳新鲜：即便 started_at 很旧也不该动
    upsert_task(conn, {"task_id": "r-live", "cli": "c", "status": "running",
                       "started_at": old, "run_id": "run-live"})
    upsert(conn, "runs", {"run_id": "run-live", "cli": "c", "alive": 1,
                          "last_heartbeat_at": fresh})
    # 等待人工但进程消失（无 run 行）
    upsert_task(conn, {"task_id": "a-hum", "cli": "c", "status": "awaiting_human",
                       "started_at": old, "needs_human": 1})
    conn.commit()

    states.reconcile_stale(conn)
    assert _status(conn, "r-end") == "interrupted"
    assert _status(conn, "r-crash") == "interrupted"
    assert _status(conn, "r-live") == "running"        # 新鲜心跳保活
    assert _status(conn, "a-hum") == "interrupted"     # awaiting_human 也收口
    assert fetch_one(conn, "SELECT needs_human n FROM tasks WHERE task_id='a-hum'")["n"] == 0
    conn.close()


def test_queued_survives_reconcile_and_enters_stalled(tmp_path):
    """queued 是在制品：僵死收口不得改判它，只能进排队卡口榜。"""
    conn = _db(tmp_path)
    upsert_task(conn, {"task_id": "q1", "cli": "c", "status": "queued",
                       "started_at": _old(), "queued_at": _old()})
    conn.commit()
    res = states.reconcile_stale(conn)
    assert res["tasks"] == 0
    assert _status(conn, "q1") == "queued"
    a = states.anomalies(conn)
    assert any(r["task_id"] == "q1" for r in a["stalled_queue"])
    assert not any(r["task_id"] == "q1" for r in a["stale_active"])
    conn.close()


# ── anomalies 七键与证据 ────────────────────────────────────────────


def _seed_anomalies(conn):
    # 1) 重复失败：同 digest 两次失败带归因
    for i in range(2):
        upsert_task(conn, {"task_id": f"rf{i}", "cli": "c", "status": "failed",
                           "error_type": "missing_dependency", "task_type": "fix",
                           "instruction_digest": "dig-rf", "instruction_head": "修构建",
                           "started_at": _old(30)})
    # 2) 重复浪费：单任务内 3 次同入参工具调用
    upsert_task(conn, {"task_id": "rw", "cli": "c", "status": "failed",
                       "error_type": "repeated_tool_waste", "task_type": "fix",
                       "started_at": _old(30)})
    for i in range(3):
        upsert_tool_call(conn, {"call_id": f"rwc{i}", "task_id": "rw", "cli": "c",
                                "tool_name": "Bash", "tool_kind": "shell",
                                "input_digest": "same", "ts": _old(20), "is_error": 1})
    # 3) 高重试：model_calls 里 attempt>=3
    upsert_task(conn, {"task_id": "mr", "cli": "c", "status": "success",
                       "task_type": "fix", "started_at": _old(30)})
    upsert(conn, "model_calls", {"call_id": "mr:m0", "task_id": "mr", "cli": "c",
                                 "model": "qwen", "attempt": 4, "max_attempts": 5,
                                 "error_type": "transport_error", "ts": _old(25)})
    # 4) 不收敛：续跑 >2
    upsert_task(conn, {"task_id": "nc", "cli": "c", "status": "interrupted",
                       "error_type": "planning_nonconvergence", "task_type": "batch",
                       "continuation_count": 3, "loop_count": 20, "started_at": _old(30)})
    # 5) 慢离群：同 task_type 3 个成功快样本 + 1 个巨慢
    for i in range(3):
        upsert_task(conn, {"task_id": f"fast{i}", "cli": "c", "status": "success",
                           "task_type": "test", "duration_ms": 100_000,
                           "started_at": _old(30)})
    upsert_task(conn, {"task_id": "slow", "cli": "c", "status": "success",
                       "task_type": "test", "duration_ms": 5_000_000,
                       "started_at": _old(30)})
    conn.commit()
    states.mark_repeats(conn)
    conn.commit()


def test_anomalies_has_the_seven_fixed_keys(tmp_path):
    conn = _db(tmp_path)
    _seed_anomalies(conn)
    a = states.anomalies(conn)
    assert set(a) == ANOMALY_KEYS
    conn.close()


def test_anomalies_surfaces_each_pattern(tmp_path):
    conn = _db(tmp_path)
    _seed_anomalies(conn)
    a = states.anomalies(conn)
    assert any(r["instruction_digest"] == "dig-rf" for r in a["recurring_failures"])
    assert any(r["task_id"] == "rw" for r in a["repeat_waste"])
    assert any(r["task_id"] == "mr" for r in a["model_retry"])
    assert any(r["task_id"] == "nc" for r in a["nonconvergence"])
    conn.close()


def test_slow_outlier_needs_same_type_baseline(tmp_path):
    conn = _db(tmp_path)
    _seed_anomalies(conn)
    a = states.anomalies(conn)
    ids = {r["task_id"] for r in a["slow_outliers"]}
    assert "slow" in ids
    assert not ({"fast0", "fast1", "fast2"} & ids)
    conn.close()


def test_slow_outlier_needs_three_success_samples(tmp_path):
    """同 task_type 成功样本不足 3 个时，没有可信基线，不得虚报慢离群。"""
    conn = _db(tmp_path)
    upsert_task(conn, {"task_id": "solo-fast", "cli": "c", "status": "success",
                       "task_type": "oneoff", "duration_ms": 100_000,
                       "started_at": _old(30)})
    upsert_task(conn, {"task_id": "solo-slow", "cli": "c", "status": "success",
                       "task_type": "oneoff", "duration_ms": 9_000_000,
                       "started_at": _old(30)})
    conn.commit()
    a = states.anomalies(conn)
    assert not any(r["task_id"] == "solo-slow" for r in a["slow_outliers"])
    conn.close()


def test_anomalies_honours_filters(tmp_path):
    conn = _db(tmp_path)
    _seed_anomalies(conn)
    # 给 rw 单独换个 cli，验证按 cli 过滤能把其它证据挡掉
    conn.execute("UPDATE tasks SET cli='other' WHERE task_id IN "
                 "('fast0','fast1','fast2','slow','mr','nc')")
    conn.commit()
    a = states.anomalies(conn, {"cli": "c"})
    ids_in = {bucket: {r.get("task_id") for r in rows} for bucket, rows in a.items()}
    assert "rw" in ids_in["repeat_waste"]
    assert "mr" not in ids_in["model_retry"]      # 换 cli 后被过滤掉
    assert "nc" not in ids_in["nonconvergence"]
    conn.close()
