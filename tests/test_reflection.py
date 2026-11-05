"""模型反思（hermes_board.reflection）与人工晋升闭环测试。

钉住 Task 11 的模型边界与人治闸门：
1. `evidence_bundle` 只打包派生摘要 + 证据 ID 白名单，反思输入不含完整消息原文；
2. `reflect` 严格解析 JSON 数组——坏 JSON / 空数组 / 超过 5 条 / 伪造证据 ID 一律不写候选；
   合法候选以 source=model_reflection、status=candidate 落 SQLite；重跑不增行；
3. `reflect` 不 import ollama——chat_fn 由外部注入，观察层不反向依赖执行客户端；
4. `review_lesson` 按 ID approve/reject 幂等；`promoted_markdown` 只收 approved、
   重复批准不产生重复文本、rejected 绝不进提示词、总量受 cap 约束。

只跑合成夹具，tmp_path 建库，不读真实 ~/.oagent、不连真实 Ollama。
跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_reflection.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board.reflection import (evidence_bundle, promoted_markdown,
                                     reflect, review_lesson)
from hermes_board.store import (connect, fetch_one, init_db, upsert_event,
                                upsert_task, upsert_tool_call)

# 只有落在原始转录里才会出现的哨兵；证据打包必须把它截掉
RAW_SENTINEL = "SENTINEL_RAW_TRANSCRIPT_SHOULD_NEVER_LEAK_" + "x" * 40


def _db(tmp_path):
    conn = connect(tmp_path / "board.db")
    init_db(conn)
    return conn


def _seed(conn):
    """一个会话两条任务（一失败一成功）+ 工具调用 + 事件，供证据打包。"""
    upsert_task(conn, {
        "task_id": "t1", "cli": "oagent", "session_id": "sess-A",
        "session_key": "sess-A", "status": "failed",
        "error_type": "tool_execution_error", "task_type": "fix",
        "prompt_profile": "strict", "started_at": "2026-11-01T10:00:00",
        # instruction_head 故意塞超长哨兵，验证反思输入按摘要截断、不带原文
        "instruction_head": "修复登录 bug。" + RAW_SENTINEL})
    upsert_task(conn, {
        "task_id": "t2", "cli": "oagent", "session_id": "sess-A",
        "session_key": "sess-A", "status": "success", "task_type": "fix",
        "prompt_profile": "strict", "started_at": "2026-11-01T10:05:00"})
    upsert_tool_call(conn, {
        "call_id": "t1:c0", "task_id": "t1", "session_key": "sess-A",
        "cli": "oagent", "tool_name": "shell", "is_error": 1,
        "input_head": "pytest -q", "ts": "2026-11-01T10:00:01"})
    upsert_event(conn, {
        "event_key": "t1:e0", "task_id": "t1", "session_key": "sess-A",
        "cli": "oagent", "type": "tool.execution.finished", "level": "error",
        "ts": "2026-11-01T10:00:02", "text": "shell 命令失败"})
    conn.commit()


def _good_item(**over):
    item = {"category": "pitfall", "title": "长输出命令要自带过滤",
            "body": "shell 结果未 head/grep 导致上下文爆炸，应过滤后再读",
            "confidence": 0.8, "evidence": ["t1"]}
    item.update(over)
    return item


# ── evidence_bundle：派生摘要 + 证据白名单，不含原文 ──────────────────────


def test_evidence_bundle_surfaces_whitelist_and_scrubs_raw(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    bundle = evidence_bundle(conn, session_id="sess-A")
    # 证据 ID 白名单覆盖任务/调用/事件
    assert set(bundle["evidence_ids"]) >= {"t1", "t2", "t1:c0", "t1:e0"}
    assert bundle["tasks"] and bundle["tool_calls"]
    # 反思输入只放摘要：哨兵原文绝不出现在 prompt（超长被截）
    assert RAW_SENTINEL not in bundle["prompt"]
    assert "t1" in bundle["prompt"]
    conn.close()


def test_evidence_bundle_honours_filters(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    upsert_task(conn, {"task_id": "z1", "cli": "other", "session_id": "sess-B",
                       "session_key": "sess-B", "status": "success",
                       "started_at": "2026-11-03T10:00:00"})
    conn.commit()
    bundle = evidence_bundle(conn, filters={"cli": "oagent"})
    ids = {t["task_id"] for t in bundle["tasks"]}
    assert ids == {"t1", "t2"}               # other 被筛掉
    assert "z1" not in bundle["evidence_ids"]
    conn.close()


# ── reflect：坏输入一律不写候选 ──────────────────────────────────────────


def _count(conn):
    return fetch_one(conn, "SELECT COUNT(*) n FROM lessons")["n"]


def test_reflect_bad_json_writes_nothing(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    wrote = reflect(conn, lambda p: "这不是 JSON [oops", session_id="sess-A")
    assert wrote == []
    assert _count(conn) == 0
    conn.close()


def test_reflect_empty_array_writes_nothing(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    wrote = reflect(conn, lambda p: "[]", session_id="sess-A")
    assert wrote == []
    assert _count(conn) == 0
    conn.close()


def test_reflect_over_limit_writes_nothing(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    six = [_good_item(title=f"经验{i}", evidence=["t1"]) for i in range(6)]
    wrote = reflect(conn, lambda p: json.dumps(six), session_id="sess-A")
    assert wrote == []
    assert _count(conn) == 0
    conn.close()


def test_reflect_forged_evidence_writes_nothing(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    forged = [_good_item(evidence=["does-not-exist"])]
    wrote = reflect(conn, lambda p: json.dumps(forged), session_id="sess-A")
    assert wrote == []
    assert _count(conn) == 0
    conn.close()


def test_reflect_missing_evidence_writes_nothing(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    wrote = reflect(conn, lambda p: json.dumps([_good_item(evidence=[])]),
                    session_id="sess-A")
    assert wrote == []
    assert _count(conn) == 0
    conn.close()


def test_reflect_valid_candidates_written(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    wrote = reflect(conn, lambda p: json.dumps([_good_item()]), session_id="sess-A")
    assert len(wrote) == 1
    row = fetch_one(conn, "SELECT * FROM lessons WHERE lesson_id=?",
                    (wrote[0]["lesson_id"],))
    assert row["source"] == "model_reflection"
    assert row["status"] == "candidate"
    assert "t1" in (row["evidence_tasks"] or "")
    # 模型置信度不能替代样本量：反思候选置信度被封顶（<0.8）
    assert row["confidence"] <= 0.6
    conn.close()


def test_reflect_rerun_is_idempotent(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    payload = json.dumps([_good_item()])
    reflect(conn, lambda p: payload, session_id="sess-A")
    first = _count(conn)
    reflect(conn, lambda p: payload, session_id="sess-A")
    assert _count(conn) == first            # 同指纹重跑不新增行
    conn.close()


def test_reflect_does_not_import_ollama(tmp_path):
    # 观察层不反向依赖执行客户端：reflection 不得 import ollama / oagent（看真正的 import，不看散文）
    import ast

    import hermes_board.reflection as refl

    tree = ast.parse(Path(refl.__file__).read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    bad = [m for m in imported if m.split(".")[0] in ("ollama", "oagent")]
    assert bad == []


# ── review_lesson：按 ID approve/reject 幂等 ─────────────────────────────


def _approved_lesson_id(conn):
    conn.execute("INSERT INTO lessons (lesson_id, kind, title, body, status, "
                 "created_at) VALUES ('les-x', 'pitfall', '标题', '正文', "
                 "'candidate', '2026-11-01T00:00:00')")
    conn.commit()
    return "les-x"


def test_review_approve_reject_idempotent(tmp_path):
    conn = _db(tmp_path)
    lid = _approved_lesson_id(conn)
    a1 = review_lesson(conn, lid, "approved")
    assert a1["status"] == "approved"
    assert a1["approved_at"]
    a2 = review_lesson(conn, lid, "approved")
    assert a2["status"] == "approved"
    assert a2["approved_at"] == a1["approved_at"]   # 重复批准不改写、不翻倍
    r = review_lesson(conn, lid, "rejected")
    assert r["status"] == "rejected"
    assert r["rejected_at"]
    conn.close()


def test_review_unknown_id_raises(tmp_path):
    import pytest
    conn = _db(tmp_path)
    with pytest.raises(KeyError):
        review_lesson(conn, "les-nope", "approved")
    conn.close()


def test_review_bad_status_raises(tmp_path):
    import pytest
    conn = _db(tmp_path)
    lid = _approved_lesson_id(conn)
    with pytest.raises(ValueError):
        review_lesson(conn, lid, "promote")
    conn.close()


# ── promoted_markdown：只收 approved、去重、受 cap 约束 ──────────────────


def test_promoted_markdown_only_approved_and_dedup(tmp_path):
    conn = _db(tmp_path)
    review_lesson(conn, _approved_lesson_id(conn), "approved")
    # 第二条 approved，正文与第一条逐字相同 → 去重后只有一条
    conn.execute("INSERT INTO lessons (lesson_id, kind, title, body, status, "
                 "created_at) VALUES ('les-y', 'pitfall', '标题', '正文', "
                 "'candidate', '2026-11-01T00:00:01')")
    conn.commit()
    review_lesson(conn, "les-y", "approved")
    md = promoted_markdown(conn)
    assert md.count("正文") == 1                       # 重复批准/相同正文不翻倍
    # rejected 绝不进提示词
    conn.execute("INSERT INTO lessons (lesson_id, kind, title, body, status, "
                 "created_at) VALUES ('les-z', 'pitfall', '拒绝项', '不该出现', "
                 "'candidate', '2026-11-01T00:00:02')")
    conn.commit()
    review_lesson(conn, "les-z", "rejected")
    assert "不该出现" not in promoted_markdown(conn)
    conn.close()


def test_promoted_markdown_respects_cap(tmp_path):
    conn = _db(tmp_path)
    lid = _approved_lesson_id(conn)
    conn.execute("UPDATE lessons SET body=? WHERE lesson_id=?", ("长" * 5000, lid))
    conn.commit()
    review_lesson(conn, lid, "approved")
    md = promoted_markdown(conn, cap=200)
    assert len(md) <= 200
    conn.close()
