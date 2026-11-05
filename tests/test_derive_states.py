"""事件流派生与状态收口测试：segments → derive → store → states。

覆盖三件事：
1. 八态判定（含「只有配额一种归因才判配额受限」这条容易写错的规则）；
2. 工具调用配对、重复调用打标、结果相关性；
3. 规划清单（plan）的 lease 语义与 project 回填。

只跑合成夹具，不读真实 ~/.qoder-cn / ~/.oagent。
跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_derive_states.py -q
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import states
from hermes_board.adapters.plan import parse_tasks
from hermes_board.adapters.segments import parse as parse_segments
from hermes_board.derive import derive
from hermes_board.store import (connect, fetch_all, fetch_one, init_db, upsert,
                                upsert_session, upsert_task, upsert_tool_call)
from hermes_board.util import norm_ts

T0 = "2026-11-01T10:00:00Z"


def _ev(seq, type_, ts=T0, turn="t1", **kw):
    rec = {"ts": ts, "seq": seq, "level": "info", "type": type_}
    if turn:
        rec["turn_id"] = turn
    rec.update(kw)
    return rec


def _run(tmp_path, events, run_id="run-1", session="sess-1", project="proj-x"):
    """写一个 segments run 文件并解析成 SessionDoc。"""
    p = tmp_path / project / session / "segments" / f"{run_id}.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events),
                 encoding="utf-8")
    return parse_segments(p, cli="qoder-cn")[0]


def _ok_turn(seq_start=1, turn="t1", **finished):
    """一段正常收尾的轮：prompt → loop → model → turn.finished。"""
    data = {"reason": "end_turn", "num_turns": finished.pop("num_turns", 3)}
    data.update(finished)
    return [
        _ev(seq_start, "input.prompt.submitted", turn=turn,
            data={"text_preview": "把构建修绿"}),
        _ev(seq_start + 1, "loop.iteration.started", turn=turn,
            loop_id="L1", data={"request_index": 0}),
        _ev(seq_start + 2, "model.response.completed", turn=turn, loop_id="L1",
            data={"model": "qwen3.5:9b-64k", "provider": "ollama",
                  "input_tokens": 1200, "output_tokens": 80, "stop_reason": "end_turn"}),
        _ev(seq_start + 3, "turn.finished", turn=turn, data=data),
    ]


def _tool_events(seq_start, turn="t1", call_id="c1", name="Bash", args="mvn -q package",
                 exit_code=0, status="success", is_error=False, gap_sec=5, shell=False):
    """一次工具调用的完整事件链。

    shell=True 时补上 tool.shell.started/finished——真实 shell 调用的 cwd/shell_type/
    exit_code 是从这两条来的；不补则用来验证退出码的回退路径。
    """
    base = "2026-11-01T10:00:%02dZ"
    out = [_ev(seq_start, "tool.requested", ts=base % 10, turn=turn, tool_call_id=call_id,
               data={"tool_name": name, "args": args})]
    if shell:
        out += [
            _ev(seq_start + 1, "tool.shell.started", ts=base % 11, turn=turn,
                tool_call_id=call_id, data={"command": args, "cwd": "/srv/proj-x",
                                            "shell_type": "bash"}),
            _ev(seq_start + 2, "tool.shell.finished", ts=base % (10 + gap_sec), turn=turn,
                tool_call_id=call_id, data={"exit_code": exit_code, "aborted": 0,
                                            "output_length": 42}),
        ]
    out.append(_ev(seq_start + 3, "tool.execution.finished", ts=base % (10 + gap_sec),
                   turn=turn, tool_call_id=call_id,
                   data={"tool_name": name, "status": status, "is_error": is_error,
                         "exit_code": exit_code, "text_chars": 42}))
    return out


def _db(tmp_path):
    conn = connect(tmp_path / "board.db")
    init_db(conn)
    return conn


# ── 切轮与八态 ──────────────────────────────────────────────────────


def test_turns_split_by_turn_id(tmp_path):
    events = _ok_turn(1, turn="t1") + _ok_turn(10, turn="t2")
    doc = _run(tmp_path, events)
    out = derive(doc)
    assert [t["turn_id"] for t in out["tasks"]] == ["t1", "t2"]
    # task_id 带 turn_id 而不是序号：同一 run 重采时轮次身份稳定，不会因插入新轮而漂移
    assert out["tasks"][0]["task_id"].endswith("#t1")
    assert all(t["status"] == "success" for t in out["tasks"])


def test_leading_events_without_turn_id_join_first_turn(tmp_path):
    events = [_ev(1, "session.config.loaded", turn="", data={"model": "qwen3.5:9b-64k"})]
    events += _ok_turn(2, turn="t1")
    out = derive(_run(tmp_path, events))
    assert len(out["tasks"]) == 1
    assert out["tasks"][0]["turn_id"] == "t1"


def test_quota_only_turn_is_quota_limited(tmp_path):
    events = [
        _ev(1, "input.prompt.submitted", data={"text_preview": "跑一轮"}),
        _ev(2, "model.request.attempt_failed",
            data={"status": 429, "error_message": "rate limit exceeded",
                  "attempt": 1, "max_attempts": 3, "retryable": 1, "will_retry": 0}),
        _ev(3, "turn.finished", data={"reason": "error"}),
    ]
    t = derive(_run(tmp_path, events))["tasks"][0]
    assert t["status"] == "quota_limited"
    assert t["error_type"] == "quota_limited"
    assert "配额" in t["status_reason"]


def test_mixed_errors_stay_failed_not_quota(tmp_path):
    """构建失败 + 429 同轮：判配额受限会把真正的实现缺陷藏起来。"""
    events = [
        _ev(1, "input.prompt.submitted", data={"text_preview": "把构建修绿"}),
    ]
    events += _tool_events(2, exit_code=1, status="error", is_error=True, name="Bash")
    events += [
        _ev(6, "model.request.attempt_failed",
            data={"status": 429, "error_message": "Too Many Requests"}),
        _ev(7, "turn.finished", data={"reason": "error",
                                      "error": "BUILD FAILURE: cannot find artifact"}),
    ]
    t = derive(_run(tmp_path, events))["tasks"][0]
    assert t["status"] == "failed"
    # 最后一条错误信号（turn.finished 带的构建失败）留档，配额噪声写进判定依据：
    # 两条信息都在，看板上不会互相掩盖。
    assert t["error_type"] == "missing_dependency"
    assert "quota_limited" in t["status_reason"]
    assert t["tool_error_count"] == 1 and t["model_error_count"] == 1


def test_timeout_status(tmp_path):
    events = [
        _ev(1, "model.request.attempt_failed",
            data={"error_message": "request timeout after 60s"}),
        _ev(2, "turn.finished", data={"reason": "error"}),
    ]
    t = derive(_run(tmp_path, events))["tasks"][0]
    assert t["status"] == "timeout" and t["error_type"] == "timeout"


def test_awaiting_human_when_permission_unresolved(tmp_path):
    events = [
        _ev(1, "input.prompt.submitted", data={"text_preview": "删掉旧产物"}),
        _ev(2, "tool.requested", tool_call_id="c9", data={"tool_name": "Bash",
                                                          "args": "rm -rf build"}),
        _ev(3, "permission.requested", tool_call_id="c9",
            data={"tool_name": "Bash", "ask_message": "允许执行 rm -rf build?"}),
    ]
    t = derive(_run(tmp_path, events))["tasks"][0]
    assert t["status"] == "awaiting_human" and t["needs_human"] == 1
    # 等待人工不是失败：不得记 error_type，否则问题层会把它当缺陷归因
    assert t["error_type"] == ""


def test_denied_permission_is_terminal_not_awaiting(tmp_path):
    events = [
        _ev(1, "tool.requested", tool_call_id="c9", data={"tool_name": "Bash",
                                                          "args": "rm -rf build"}),
        _ev(2, "permission.requested", tool_call_id="c9",
            data={"tool_name": "Bash", "ask_message": "允许执行?"}),
        _ev(3, "permission.resolved", tool_call_id="c9",
            data={"allowed": False, "source": "user", "decision_behavior": "deny",
                  "duration_ms": 4200}),
        _ev(4, "tool.execution.finished", tool_call_id="c9",
            data={"tool_name": "Bash", "status": "denied", "is_error": True}),
        _ev(5, "turn.finished", data={"reason": "error"}),
    ]
    out = derive(_run(tmp_path, events))
    t = out["tasks"][0]
    assert t["status"] == "failed" and t["error_type"] == "tool_denied"
    tc = out["tool_calls"][0]
    assert tc["permission_source"] == "user" and tc["allowed"] == 0
    assert tc["human_wait_ms"] == 4200.0
    assert t["human_wait_ms"] == 4200.0


def test_running_then_interrupted(tmp_path):
    events = [_ev(1, "input.prompt.submitted", data={"text_preview": "干活"})]
    doc = _run(tmp_path, events)
    assert doc.status == "running"
    assert derive(doc)["tasks"][0]["status"] == "running"

    # 同一份事件、会话已收尾（进程退出）→ 没有终态信号就是中断
    doc.status = "unknown"
    assert derive(doc)["tasks"][0]["status"] == "interrupted"


def test_abort_turn_without_error_text_is_not_success(tmp_path):
    """turn.finished 带非正常终止原因（abort 等）但没错误文本：错误归因分类为空，
    「有完成信号」不得把它判成成功——用户中断不是「干完了」，判虚高会污染成功率。"""
    events = [
        _ev(1, "input.prompt.submitted", data={"text_preview": "干活"}),
        _ev(2, "turn.finished", data={"reason": "abort"}),
    ]
    doc = _run(tmp_path, events)
    assert doc.status == "interrupted"
    t = derive(doc)["tasks"][0]
    assert t["status"] == "interrupted"
    assert "终止原因" in t["status_reason"]


def test_success_turn_carries_structured_counters(tmp_path):
    events = _ok_turn(1, num_turns=7)
    events += _tool_events(20, name="Edit", args="改 store.py")
    events += [
        _ev(30, "compression.progress", data={"stage": "done", "trigger": "auto",
                                              "tokens_before_compact": 91000}),
        _ev(31, "loop.iteration.finished", loop_id="L1",
            data={"reason": "end_turn", "tool_use_count": 2}),
    ]
    t = derive(_run(tmp_path, events))["tasks"][0]
    assert t["status"] == "success"
    assert t["num_turns"] == 7
    assert t["loop_count"] == 1
    assert t["tokens_before_compact"] == 91000
    assert t["input_tokens"] == 1200 and t["output_tokens"] == 80
    assert t["cache_read_tokens"] == 0
    assert json.loads(t["detail"])["turn_reasons"] == ["end_turn", "end_turn"]


def test_model_row_uses_local_endpoint_and_retry_fields(tmp_path):
    events = [
        _ev(1, "model.request.attempt_failed",
            data={"model": "qwen3.5:9b-64k", "status": 503,
                  "error_message": "model qwen3.5:9b-64k not found",
                  "error_name": "ModelUnavailable", "attempt": 2, "max_attempts": 3,
                  "retryable": 1, "will_retry": 1}),
        _ev(2, "model.response.completed",
            data={"model": "qwen3.5:9b-64k", "provider": "ollama",
                  "input_tokens": 10, "output_tokens": 5, "stop_reason": "length",
                  "cache_read_input_tokens": 7}),
    ]
    out = derive(_run(tmp_path, events))
    rows = out["model_calls"]
    assert rows[0]["endpoint_kind"] == "local"
    assert rows[0]["error_type"] == "model_unavailable"
    assert rows[0]["attribution"] == "model"        # 七类问题域，与 issues.CATALOG_KEYS 同口径
    assert rows[0]["error_code"] == "ModelUnavailable"
    assert rows[0]["attempt"] == 2 and rows[0]["will_retry"] == 1
    assert rows[0]["http_status"] == 503
    # finish_reason=length 记成截断而不是普通错误
    assert rows[1]["error_type"] == "truncated_output" and rows[1]["truncated"] == 1
    assert rows[1]["cache_read"] == 7


def test_model_error_keeps_top_level_kind_but_records_the_cause_chain(tmp_path):
    """实测里 error_message 常是没有信息量的包装文案（"Network attempt failed at
    unknown"），真根因只写在 error_cause_chain 末端。

    归因仍按顶层文案判 transport_error，**不**把链条里的 ETIMEOUT 抬进 error_text：
    那样 classify_error 会判成 timeout，把「网络出不去」误导成「任务跑太久」，而两者
    处置手段完全不同（前者查出口/代理，后者查检查点与超时档）。链条只作诊断细节留档。
    """
    events = [
        _ev(1, "model.request.attempt_failed",
            data={"error_message": "Network attempt failed at unknown",
                  "error_name": "NetworkAttemptError", "attempt": 1, "max_attempts": 5,
                  "retryable": 0, "will_retry": 0,
                  "error_cause_chain": [
                      {"name": "NetworkAttemptError",
                       "message": "Network attempt failed at unknown"},
                      {"name": "TypeError", "code": "ETIMEOUT",
                       "message": "getaddrinfo ETIMEOUT api.vendor.test"}]}),
    ]
    rows = derive(_run(tmp_path, events))["model_calls"]
    assert rows[0]["error_type"] == "transport_error"   # 不被链条里的 ETIMEOUT 带跑
    assert rows[0]["attribution"] == "resource"
    chain = rows[0]["error_chain"] or ""
    assert "ETIMEOUT" in chain and "TypeError" in chain, "根因没留档，等于没诊断价值"
    assert "NetworkAttemptError" in chain               # 链条顺序保留，不是只取末层
    assert rows[0]["will_retry"] == 0


def test_events_only_keep_process_signals(tmp_path):
    events = _ok_turn(1) + _tool_events(20)
    events += [_ev(25, "model.request.started", loop_id="L1",
                   data={"model": "qwen3.5:9b-64k", "request_index": 1}),
               _ev(30, "permission.requested", tool_call_id="c1",
                   data={"ask_message": "允许?"}),
               _ev(31, "compression.progress", data={"stage": "start"}),
               _ev(32, "loop.iteration.finished", loop_id="L1",
                   data={"reason": "end_turn", "tool_use_count": 1})]
    out = derive(_run(tmp_path, events))
    types = {e["type"] for e in out["events"]}
    # events.type 存的是源里的原始事件类型，不是归一后的 kind——排查时要能对上原文
    assert {"turn.finished", "loop.iteration.finished",
            "permission.requested", "compression.progress"} <= types
    # 每条 shell.started / model.request.started 都已在 tool_calls / model_calls 里有
    # 结构化行，重复落 events 只会把库撑大
    assert "tool.requested" not in types
    assert "model.request.started" not in types
    assert all(e["task_id"] == out["tasks"][0]["task_id"] for e in out["events"])


def test_tool_pairing_keeps_one_row_with_duration(tmp_path):
    events = _ok_turn(1) + _tool_events(20, gap_sec=7, shell=True)
    out = derive(_run(tmp_path, events))
    # requested / shell.started / shell.finished / execution.finished 四条事件 = 一次调用
    assert len(out["tool_calls"]) == 1
    tc = out["tool_calls"][0]
    assert tc["tool_kind"] == "shell"
    assert tc["is_error"] == 0 and tc["exit_code"] == 0
    assert tc["duration_ms"] == 7000          # 源里不落工具耗时，用两条事件的时间差补
    assert tc["output_chars"] == 42
    assert tc["cwd"] == "/srv/proj-x" and tc["shell_type"] == "bash"
    assert tc["finished_at"] == "2026-11-01T10:00:17"


def test_exit_code_survives_missing_shell_events(tmp_path):
    """非 shell 工具（或 shell.finished 缺失）时，退出码从 execution.finished 回退取。"""
    events = _ok_turn(1) + _tool_events(20, name="mvn_build", exit_code=2,
                                        status="error", is_error=True)
    tc = derive(_run(tmp_path, events))["tool_calls"][0]
    assert tc["exit_code"] == 2 and tc["is_error"] == 1


# ── 状态收口 ────────────────────────────────────────────────────────


def test_mark_repeats_flags_identical_calls(tmp_path):
    conn = _db(tmp_path)
    task_id = "qoder-cn:s#t1"
    upsert_task(conn, {"task_id": task_id, "cli": "qoder-cn", "status": "failed"})
    for i in range(3):
        upsert_tool_call(conn, {"call_id": f"c{i}", "task_id": task_id,
                                "cli": "qoder-cn", "tool_name": "Bash",
                                "input_digest": "same-digest", "ts": T0,
                                "is_error": 1, "error_type": "missing_dependency"})
    upsert_tool_call(conn, {"call_id": "uniq", "task_id": task_id, "cli": "qoder-cn",
                            "tool_name": "Read", "input_digest": "other", "ts": T0})
    conn.commit()
    res = states.mark_repeats(conn)
    assert res["marked"] == 4 and res["waste_groups"] == 1 and res["waste_calls"] == 3
    rows = fetch_all(conn, "SELECT call_id, repeat_seq, repeat_count FROM tool_calls "
                           "WHERE input_digest='same-digest' ORDER BY repeat_seq")
    assert [r["repeat_seq"] for r in rows] == [1, 2, 3]
    assert all(r["repeat_count"] == 3 for r in rows)
    waste = states.repeat_waste(conn)
    assert len(waste) == 1 and waste[0]["times"] == 3
    conn.close()


def test_related_to_outcome_picks_the_decisive_call(tmp_path):
    conn = _db(tmp_path)
    ok, bad = "s#t1", "s#t2"
    upsert_task(conn, {"task_id": ok, "cli": "c", "status": "success"})
    upsert_tool_call(conn, {"call_id": "read1", "task_id": ok, "cli": "c",
                            "tool_name": "Read", "tool_kind": "file", "is_error": 0,
                            "ts": "2026-11-01T10:00:01"})
    upsert_tool_call(conn, {"call_id": "edit1", "task_id": ok, "cli": "c",
                            "tool_name": "Edit", "tool_kind": "edit", "is_error": 0,
                            "ts": "2026-11-01T10:00:09"})
    upsert_task(conn, {"task_id": bad, "cli": "c", "status": "failed",
                       "error_type": "missing_dependency"})
    upsert_tool_call(conn, {"call_id": "mvn1", "task_id": bad, "cli": "c",
                            "tool_name": "Bash", "tool_kind": "shell", "is_error": 1,
                            "error_type": "missing_dependency",
                            "ts": "2026-11-01T10:00:02"})
    conn.commit()
    assert states.mark_related(conn) == 2
    # 成功轮：最后一次改动型调用决定结局；读取型调用不算
    assert fetch_one(conn, "SELECT related_to_outcome r FROM tool_calls "
                           "WHERE call_id='edit1'")["r"] == 1
    assert fetch_one(conn, "SELECT related_to_outcome r FROM tool_calls "
                           "WHERE call_id='read1'")["r"] == 0
    # 失败轮：与任务同归因的调用即元凶
    assert fetch_one(conn, "SELECT related_to_outcome r FROM tool_calls "
                           "WHERE call_id='mvn1'")["r"] == 1
    conn.close()


def test_reconcile_stale_respects_process_probe(tmp_path):
    conn = _db(tmp_path)
    old = norm_ts(time.time() - 3 * 3600)
    fresh = norm_ts(time.time() - 60)
    for tid, ended, run_id in (("dead", old, "r-dead"), ("alive", old, "r-alive"),
                               ("recent", fresh, "r-recent")):
        upsert_task(conn, {"task_id": tid, "cli": "c", "status": "running",
                           "ended_at": ended, "run_id": run_id})
    upsert(conn, "runs", {"run_id": "r-alive", "cli": "c", "alive": 1})
    conn.commit()
    res = states.reconcile_stale(conn)
    assert res["tasks"] == 1
    # 进程探针说还活着 → 不动它；只是刚起 → 也不动它
    assert fetch_one(conn, "SELECT status FROM tasks WHERE task_id='dead'")["status"] \
        == "interrupted"
    assert fetch_one(conn, "SELECT status FROM tasks WHERE task_id='alive'")["status"] \
        == "running"
    assert fetch_one(conn, "SELECT status FROM tasks WHERE task_id='recent'")["status"] \
        == "running"
    conn.close()


def test_reconcile_stale_uses_started_at_for_plan_tasks(tmp_path):
    """plan 任务走 TASK_PARSERS 不经 derive，ended_at 永远为 None。
    若只看 ended_at 就跳过，规划清单里的僵尸 running 卡永远堆积在看板上。
    应该退回 started_at 做时间判定，这才是真正的「上次见到它的时间」。"""
    conn = _db(tmp_path)
    old = norm_ts(time.time() - 3 * 3600)    # 3h 前，超过 STALE_AFTER_MIN=120
    # plan 卡：ended_at=None，started_at=old，origin=plan
    upsert_task(conn, {"task_id": "stale-plan", "cli": "qoder-plan", "status": "running",
                       "started_at": old, "ended_at": None, "origin": "plan"})
    # segments 任务：ended_at=None 但 started_at=fresh（刚起），不该被动
    fresh = norm_ts(time.time() - 60)
    upsert_task(conn, {"task_id": "fresh-plan", "cli": "qoder-plan", "status": "running",
                       "started_at": fresh, "ended_at": None, "origin": "plan"})
    conn.commit()
    res = states.reconcile_stale(conn)
    assert res["tasks"] == 1, "应该只收口 stale-plan，不动 fresh-plan"
    assert fetch_one(conn, "SELECT status FROM tasks WHERE task_id='stale-plan'")["status"] \
        == "interrupted"
    assert fetch_one(conn, "SELECT status FROM tasks WHERE task_id='fresh-plan'")["status"] \
        == "running"
    conn.close()


def test_stale_plan_card_from_terminal_session_is_reclassified(tmp_path):
    """会话已终态、plan 卡还在排队且超期 → 收口成 interrupted（abandoned 口径）。

    这类卡永远等不到消费者：会话 todo 清单不是调度队列，写卡的会话结束后
    排队卡就是死档，留在 queued 只会污染看板「排队卡口」。
    """
    conn = _db(tmp_path)
    old = norm_ts(time.time() - 10 * 86400)   # 10 天，超过 7 天阈值
    upsert_task(conn, {"task_id": "plan-dead", "cli": "qoder-plan", "origin": "plan",
                       "session_id": "s-dead", "status": "queued", "queued_at": old})
    upsert_session(conn, {"session_key": "qoder-segments:s-dead:r1",
                          "cli": "qoder-segments", "session_id": "s-dead",
                          "status": "interrupted"})
    conn.commit()
    res = states.reconcile_stale_plan(conn)
    assert res["tasks"] == 1
    row = fetch_one(conn, "SELECT status, status_reason FROM tasks "
                          "WHERE task_id='plan-dead'")
    assert row["status"] == "interrupted"
    assert "终态" in row["status_reason"] and "排队" in row["status_reason"]
    conn.close()


def test_reconcile_wires_stale_plan_into_analyze_flow(tmp_path):
    """analyze/report 走 states.reconcile：plan 死档收口必须挂在总编排里，
    否则每次刷新看板都还得手动调 reconcile_stale_plan，排队卡口依旧虚高。"""
    conn = _db(tmp_path)
    old = norm_ts(time.time() - 10 * 86400)
    upsert_task(conn, {"task_id": "plan-dead", "cli": "qoder-plan", "origin": "plan",
                       "session_id": "s-dead", "status": "queued", "queued_at": old})
    upsert_session(conn, {"session_key": "qoder-segments:s-dead:r1", "cli": "qoder-segments",
                          "session_id": "s-dead", "status": "failed"})
    conn.commit()
    res = states.reconcile(conn)
    assert res["stale_plan"]["tasks"] == 1
    assert fetch_one(conn, "SELECT status FROM tasks WHERE task_id='plan-dead'") \
        ["status"] == "interrupted"
    conn.close()


def test_stale_plan_protects_cards_of_live_sessions_and_recent_ones(tmp_path):
    """保活四种：会话未终态（running）、会话查无此形、卡排队未满 7 天、非 plan 来源。"""
    conn = _db(tmp_path)
    old = norm_ts(time.time() - 10 * 86400)
    fresh = norm_ts(time.time() - 86400)
    # 1) 会话还在跑：卡可能马上被自己领走
    upsert_task(conn, {"task_id": "plan-live", "cli": "qoder-plan", "origin": "plan",
                       "session_id": "s-live", "status": "queued", "queued_at": old})
    upsert_session(conn, {"session_key": "qoder-segments:s-live:r1", "cli": "qoder-segments",
                          "session_id": "s-live", "status": "running"})
    # 2) 会话没有行：无从确认它不会回来
    upsert_task(conn, {"task_id": "plan-ghost", "cli": "qoder-plan", "origin": "plan",
                       "session_id": "s-ghost", "status": "queued", "queued_at": old})
    # 3) 会话终态但卡只排了 1 天：没到阈值
    upsert_task(conn, {"task_id": "plan-new", "cli": "qoder-plan", "origin": "plan",
                       "session_id": "s-dead2", "status": "queued", "queued_at": fresh})
    upsert_session(conn, {"session_key": "qoder-segments:s-dead2:r1",
                          "cli": "qoder-segments", "session_id": "s-dead2",
                          "status": "success"})
    # 4) 超期且会话终态，但 origin 是事件流（turn）：不在本手范围
    upsert_task(conn, {"task_id": "turn-old", "cli": "qoder-cn", "origin": None,
                       "session_id": "s-dead3", "status": "queued", "queued_at": old})
    upsert_session(conn, {"session_key": "qoder-segments:s-dead3:r1",
                          "cli": "qoder-segments", "session_id": "s-dead3",
                          "status": "failed"})
    conn.commit()
    res = states.reconcile_stale_plan(conn)
    assert res["tasks"] == 0
    for tid in ("plan-live", "plan-ghost", "plan-new", "turn-old"):
        assert fetch_one(conn, "SELECT status FROM tasks WHERE task_id=?", (tid,)) \
            ["status"] == "queued"
    conn.close()


def test_backfill_projects_joins_plan_and_turn_rows(tmp_path):
    conn = _db(tmp_path)
    # plan 卡的 session_key 是 qoder-cn:<sid>，segments 会话是 qoder-cn:<sid>:<run>，
    # 两者只能靠 session_id 对齐
    upsert_session(conn, {"session_key": "qoder-cn:sess-9:run-1", "cli": "qoder-cn",
                          "session_id": "sess-9", "project": "proj-x"})
    upsert_task(conn, {"task_id": "qoder-cn:sess-9#task1", "cli": "qoder-cn",
                       "session_id": "sess-9", "session_key": "qoder-cn:sess-9",
                       "origin": "plan", "status": "queued"})
    upsert_task(conn, {"task_id": "orphan#1", "cli": "c", "origin": "plan",
                       "status": "queued"})
    conn.commit()
    assert states.backfill_projects(conn) == 1
    assert fetch_one(conn, "SELECT project FROM tasks WHERE task_id LIKE 'qoder-cn:sess-9%'")\
        ["project"] == "proj-x"
    assert fetch_one(conn, "SELECT project FROM tasks WHERE task_id='orphan#1'")\
        ["project"] is None
    conn.close()


def test_rollup_separates_terminal_from_work_in_progress(tmp_path):
    conn = _db(tmp_path)
    plan = [("queued", "plan"), ("queued", "plan"), ("running", "turn"),
            ("success", "turn"), ("success", "turn"), ("failed", "turn"),
            ("awaiting_human", "turn")]
    for i, (status, origin) in enumerate(plan):
        upsert_task(conn, {"task_id": f"k{i}", "cli": "qoder-cn", "project": "proj-x",
                           "status": status, "origin": origin})
    conn.commit()
    r = states.rollup(conn)
    assert r["total"] == 7 and r["queued"] == 2 and r["awaiting_human"] == 1
    # 分母只含终态（success/failed/interrupted/timeout/quota_limited）：把排队中、
    # 运行中、等待人工这些在制品算进去会让成功率随队列长度漂移
    assert r["terminal"] == 3
    assert r["terminal_rate"] == round(2 / 3, 4)
    assert r["by_project"]["proj-x"]["success"] == 2
    assert r["by_origin"]["plan"] == {"queued": 2}
    assert set(r["by_status"]) >= set(states.errors.TASK_STATUSES)
    conn.close()


# ── plan 卡 started_at 精度 ─────────────────────────────────────────


def test_plan_running_uses_card_mtime_not_begin_at(tmp_path):
    """in_progress 卡的 started_at 应该是文件 mtime（最后状态更新时间），
    而不是 biz.begin_at（session 启动时间）——否则僵死判定会拿几小时前的
    session 时刻来判断一个刚刚还在动的任务。"""
    d = tmp_path / "sess-mt"
    d.mkdir()
    card = d / "5.json"
    card.write_text(json.dumps({
        "id": "5", "subject": "测试任务", "description": "",
        "status": "in_progress", "blockedBy": [],
        "businessInfo": {"begin_at": "2026-11-01T00:00:00Z", "id": "run-5"}
    }), encoding="utf-8")
    # 把文件 mtime 设成 30 分钟前（模拟「刚刚被领取」）
    recent = time.time() - 30 * 60
    os.utime(card, (recent, recent))
    row = parse_tasks(card)[0]
    assert row["status"] == "running"
    # started_at 应该用文件 mtime，而不是 begin_at（2026-11-01）
    assert "2026-11-01" not in (row["started_at"] or ""), \
        f"started_at={row['started_at']} 仍是 begin_at，应该来自文件 mtime"


def test_plan_pending_lease_uses_lease_mtime(tmp_path):
    """pending+lease 卡的 started_at 用 lease 文件 mtime（领取时间），
    不用 biz.begin_at（session 启动时间）。"""
    d = tmp_path / "sess-lm"
    (d / ".task-locks").mkdir(parents=True)
    card = d / "6.json"
    card.write_text(json.dumps({
        "id": "6", "subject": "租约任务", "description": "",
        "status": "pending", "blockedBy": [],
        "businessInfo": {"begin_at": "2026-11-01T00:00:00Z", "id": "run-6"}
    }), encoding="utf-8")
    lease = d / ".task-locks" / "6.lease"
    lease.write_text("pid=1", encoding="utf-8")
    # lease mtime = 1 小时前（模拟「领取后一直运行」）
    lease_ts = time.time() - 3600
    os.utime(lease, (lease_ts, lease_ts))
    row = parse_tasks(card)[0]
    assert row["status"] == "running"
    assert "2026-11-01" not in (row["started_at"] or ""), \
        f"started_at={row['started_at']} 仍是 begin_at，应该来自 lease mtime"


# ── 规划清单 lease 语义 ─────────────────────────────────────────────


def _card(tmp_path, tid, status, session="sess-1", lease=False, **extra):
    d = tmp_path / session
    d.mkdir(parents=True, exist_ok=True)
    card = {"id": tid, "subject": f"任务 {tid}", "description": "干活",
            "status": status, "blockedBy": extra.pop("blocked_by", []),
            "businessInfo": {"begin_at": T0, "id": f"run-{tid}",
                             "model_key": "qwen3.5:9b-64k", "name": "演示目标"}}
    card.update(extra)
    p = d / f"{tid}.json"
    p.write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")
    if lease:
        locks = d / ".task-locks"
        locks.mkdir(exist_ok=True)
        (locks / f"{tid}.lease").write_text("pid=1", encoding="utf-8")
    return p


def test_plan_pending_with_lease_is_running(tmp_path):
    row = parse_tasks(_card(tmp_path, "1", "pending", lease=True))[0]
    assert row["status"] == "running"
    assert row["status_reason"] == "plan_status=pending+lease"
    assert row["origin"] == "plan" and row["session_id"] == "sess-1"


def test_plan_completed_keeps_status_even_with_stale_lease(tmp_path):
    """.lease 完成后不会被删除，本机会留下大量「completed + lease 仍在」的文件。"""
    row = parse_tasks(_card(tmp_path, "2", "completed", lease=True))[0]
    assert row["status"] == "success"
    assert row["status_reason"] == "plan_status=completed"
    assert row["ended_at"]


def test_plan_blocked_is_queued_and_needs_human(tmp_path):
    row = parse_tasks(_card(tmp_path, "3", "blocked", blocked_by=["1", "2"]))[0]
    assert row["status"] == "queued" and row["needs_human"] == 1
    assert json.loads(row["detail"])["blocked_by"] == ["1", "2"]
    detail = json.loads(row["detail"])
    assert detail["goal"] == "演示目标"


def test_plan_bad_file_yields_no_rows(tmp_path):
    p = tmp_path / "sess-x" / "9.json"
    p.parent.mkdir(parents=True)
    p.write_text("{ not json", encoding="utf-8")
    assert parse_tasks(p) == []


# ── 九态显式终态优先（oagent.events.v1）─────────────────────────────


def test_explicit_denied_beats_text_inference(tmp_path):
    """CLI 已判定 denied 终态：派生层不得用文本推断把它改写掉。"""
    events = [
        _ev(1, "input.prompt.submitted", data={"text_preview": "删掉生产库"}),
        _ev(2, "turn.finished", data={"status": "denied",
                                      "error_type": "user_denied",
                                      "reason": "user_rejected"}),
    ]
    doc = _run(tmp_path, events)
    t = derive(doc)["tasks"][0]
    assert t["status"] == "denied"
    assert t["error_type"] == "user_denied"
    assert "显式终态" in t["status_reason"]
    assert doc.status == "denied"


def test_explicit_terminal_carries_counters_and_profile(tmp_path):
    """turn.finished 显式计数/画像直接覆盖结构化回退值，兼容旧事件缺省。"""
    events = [
        _ev(1, "input.prompt.submitted", data={"text_preview": "跑长任务"}),
        _ev(2, "turn.finished", data={
            "status": "timeout", "error_type": "service_timeout",
            "task_type": "batch", "prompt_profile": "strict",
            "in_tok": 5000, "out_tok": 120, "model_req": 8, "model_fail": 2,
            "tool_calls": 15, "tool_err": 3}),
    ]
    t = derive(_run(tmp_path, events))["tasks"][0]
    assert (t["status"], t["error_type"]) == ("timeout", "service_timeout")
    assert t["task_type"] == "batch" and t["prompt_profile"] == "strict"
    assert t["input_tokens"] == 5000 and t["output_tokens"] == 120
    assert t["model_count"] == 8 and t["model_error_count"] == 2
    assert t["tool_count"] == 15 and t["tool_error_count"] == 3


def test_each_turn_keeps_its_own_explicit_status(tmp_path):
    """两回合各自显式终态/画像互不污染——一个 turn = 一个 task。"""
    events = [
        _ev(1, "input.prompt.submitted", turn="t1", data={"text_preview": "改A"}),
        _ev(2, "turn.finished", turn="t1",
            data={"status": "success", "task_type": "fix",
                  "prompt_profile": "relaxed", "in_tok": 100, "out_tok": 5}),
        _ev(3, "input.prompt.submitted", turn="t2", data={"text_preview": "测B"}),
        _ev(4, "turn.finished", turn="t2",
            data={"status": "failed", "error_type": "tool_execution_error",
                  "task_type": "test", "in_tok": 200, "out_tok": 7}),
    ]
    tasks = derive(_run(tmp_path, events))["tasks"]
    assert [x["turn_id"] for x in tasks] == ["t1", "t2"]
    by_turn = {x["turn_id"]: x for x in tasks}
    assert by_turn["t1"]["status"] == "success" and by_turn["t1"]["task_type"] == "fix"
    assert by_turn["t1"]["input_tokens"] == 100
    assert by_turn["t2"]["status"] == "failed"
    assert by_turn["t2"]["error_type"] == "tool_execution_error"
    assert by_turn["t2"]["task_type"] == "test"


def test_legacy_abort_turn_still_interrupted(tmp_path):
    """不带显式 status 的老 abort 事件：仍走文本推断收口为 interrupted。"""
    events = [
        _ev(1, "input.prompt.submitted", data={"text_preview": "干活"}),
        _ev(2, "turn.finished", data={"reason": "abort"}),
    ]
    t = derive(_run(tmp_path, events))["tasks"][0]
    assert t["status"] == "interrupted"
    assert t["task_type"] is None and t["prompt_profile"] is None


def test_bad_trailing_line_kept_prior_explicit_terminal(tmp_path):
    """末行损坏被 iter_jsonl 跳过，但之前已解析的显式 denied 终态必须保留。"""
    good = [
        _ev(1, "input.prompt.submitted", data={"text_preview": "危险操作"}),
        _ev(2, "turn.finished", data={"status": "denied", "error_type": "user_denied"}),
    ]
    p = tmp_path / "proj-x" / "sess-1" / "segments" / "run-1.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(json.dumps(e, ensure_ascii=False) for e in good)
    p.write_text(body + "\n{ 这是一行坏 JSON", encoding="utf-8")
    doc = parse_segments(p, cli="qoder-cn")[0]
    t = derive(doc)["tasks"][0]
    assert t["status"] == "denied" and t["error_type"] == "user_denied"


# ── run 生命周期派生 ────────────────────────────────────────────────


def test_run_lifecycle_derives_single_run_row(tmp_path):
    events = [
        _ev(1, "run.started", turn="", data={"status": "running", "pid": 4321}),
        _ev(2, "run.heartbeat", turn="", ts="2026-11-01T10:05:00Z", data={"pid": 4321}),
        _ev(3, "run.finished", turn="", ts="2026-11-01T10:09:00Z",
            data={"status": "completed", "alive": 0, "exit_code": 0}),
    ] + _ok_turn(10)
    out = derive(_run(tmp_path, events))
    runs = out["runs"]
    assert len(runs) == 1
    r = runs[0]
    assert r["run_id"] == "run-1"
    assert r["status"] == "completed" and r["alive"] == 0 and r["exit_code"] == 0
    assert r["pid"] == 4321
    assert r["started_at"] == "2026-11-01T10:00:00"
    assert r["ended_at"] == "2026-11-01T10:09:00"
    assert r["last_heartbeat_at"] == "2026-11-01T10:05:00"


def test_run_without_finished_row_keeps_alive(tmp_path):
    """崩溃场景：没有 run.finished → ended_at 为空、alive 保持 1，交看板 reconcile 收口。"""
    events = [
        _ev(1, "run.started", turn="", data={"status": "running", "pid": 99}),
        _ev(2, "run.heartbeat", turn="", ts="2026-11-01T10:03:00Z", data={"pid": 99}),
    ] + _ok_turn(10)
    r = derive(_run(tmp_path, events))["runs"][0]
    assert r["alive"] == 1 and r["status"] == "running"
    assert r["ended_at"] is None
    assert r["last_heartbeat_at"] == "2026-11-01T10:03:00"


def test_run_rows_persist_and_migrate(tmp_path):
    """run 行落库幂等，新列（status/ended_at/last_heartbeat_at/exit_code）写进真列。"""
    conn = _db(tmp_path)
    row = {"run_id": "r-x", "cli": "oagent", "status": "completed", "alive": 0,
           "exit_code": 0, "ended_at": "2026-11-01T10:09:00",
           "last_heartbeat_at": "2026-11-01T10:05:00"}
    assert upsert(conn, "runs", row) == 1
    assert upsert(conn, "runs", row) == 1
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    got = fetch_one(conn, "SELECT * FROM runs WHERE run_id='r-x'")
    assert got["status"] == "completed" and got["ended_at"] == "2026-11-01T10:09:00"
    assert got["last_heartbeat_at"] == "2026-11-01T10:05:00"
    conn.close()
