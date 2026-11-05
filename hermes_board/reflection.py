"""模型反思层：把派生证据交给**注入的** chat_fn，严格校验后落成 lessons 候选，
并提供人工晋升闸门（`review_lesson` / `promoted_markdown`）。

四条边界纪律（对应设计案 §9）：
1. **只喂派生摘要**：`evidence_bundle` 从 SQLite 读任务/工具/模型/事件的脱敏短摘要，
   绝不拼接完整原始转录——模型能看到的，看板早就看过了，且都过了 safe_text 三道关；
2. **不反向依赖执行层**：本模块不 import ollama、不 import oagent；`chat_fn(prompt)->str`
   由 `oagent reflect` 注入，观察层与执行层解耦；
3. **严格合同**：模型只能返回规定 JSON 数组。坏 JSON、空数组、超过 `MAX_REFLECTION_ITEMS`
   条、引用白名单外（或不含）证据 ID 的条目，一律不写候选；模型自报置信度不能替代
   样本量与规则校验（在 `lessons.upsert_model_candidate` 里按样本封顶）；
4. **人治闸门**：反思产物永远是 candidate，只有人工 `review_lesson(...,"approved")` 才会
   进 `promoted_markdown`；rejected 永不进，相同正文去重，总量受 cap 约束。
"""
from __future__ import annotations

import json
from typing import Callable

from .filters import task_scope
from .lessons import upsert_model_candidate
from .store import fetch_all, fetch_one
from .util import digest, head, now_iso, safe_text

# 一次反思最多采纳的经验条数：超出即视为模型没守住合同，整批丢弃
MAX_REFLECTION_ITEMS = 5
# 证据打包时单条摘要的展示上限（字符），确保 prompt 不带原文长尾
_HEAD = 60


def _task_rows_for_bundle(conn, session_id: str | None, filters: dict | None,
                          limit: int) -> list[dict]:
    scope, params = task_scope(filters, alias="t")
    where = "WHERE 1=1" + scope
    if session_id:
        where += " AND (t.session_id = ? OR t.session_key = ?)"
        params = [*params, session_id, session_id]
    return fetch_all(
        conn,
        f"""SELECT t.task_id, t.cli, t.status, t.error_type, t.task_type,
                   t.prompt_profile, t.instruction_head, t.duration_ms
            FROM tasks t {where}
            ORDER BY t.started_at DESC LIMIT ?""", (*params, limit))


def _render_prompt(tasks: list[dict], tools: list[dict], models: list[dict],
                   events: list[dict], whitelist: list[str]) -> str:
    lines = [
        "你是 agent 执行经验提炼器。下面是若干任务的派生摘要（已脱敏，不含原始转录全文）。",
        "只输出一个 JSON 数组，最多 5 条，不要任何其他文字，格式：",
        '[{"category":"pitfall|best_practice|recommendation|process",'
        '"title":"一句话标题","body":"具体经验(中文,≤200字)","confidence":0.0到1.0,'
        '"evidence":["证据ID"]}]',
        f"可用证据ID白名单: {json.dumps(whitelist, ensure_ascii=False)}",
        "",
        "任务：",
    ]
    for t in tasks:
        lines.append(
            f"- {t['task_id']} [{t['cli'] or '-'}/{t['status']}] "
            f"type={t['task_type'] or '-'} profile={t['prompt_profile'] or '-'} "
            f"err={t['error_type'] or '-'} :: {head(t['instruction_head'], _HEAD)}")
    if tools:
        lines.append("工具调用：")
        for c in tools:
            lines.append(f"- {c['call_id']} {c['tool_name']} "
                         f"{'err' if c['is_error'] else 'ok'} "
                         f":: {head(c['input_head'], _HEAD)}")
    if models:
        lines.append("模型调用：")
        for m in models:
            lines.append(f"- {m['call_id']} {m['model'] or '-'} "
                         f"attempt={m['attempt'] or 1} err={m['error_type'] or '-'}")
    if events:
        lines.append("事件：")
        for e in events:
            lines.append(f"- {e['event_key']} [{e['level'] or '-'}] {e['type']} "
                         f":: {head(e['text'], _HEAD)}")
    return "\n".join(lines)


def evidence_bundle(conn, session_id: str | None = None,
                    filters: dict | None = None, limit: int = 20) -> dict:
    """把派生库里的任务/工具/模型/事件摘要打包成反思输入，附证据 ID 白名单。

    白名单是 `reflect` 校验模型引用是否造假的唯一依据；prompt 只含脱敏短摘要，
    任何超长原文都会被 `head` 截断，不会整段喂给模型。
    """
    tasks = _task_rows_for_bundle(conn, session_id, filters, limit)
    tools: list[dict] = []
    models: list[dict] = []
    events: list[dict] = []
    whitelist = [t["task_id"] for t in tasks]
    if whitelist:
        marks = ",".join("?" for _ in whitelist)
        tools = fetch_all(
            conn, f"SELECT call_id, task_id, tool_name, is_error, input_head "
                  f"FROM tool_calls WHERE task_id IN ({marks}) "
                  f"ORDER BY ts, call_id", whitelist)
        models = fetch_all(
            conn, f"SELECT call_id, task_id, model, attempt, error_type "
                  f"FROM model_calls WHERE task_id IN ({marks}) "
                  f"ORDER BY ts, call_id", whitelist)
        events = fetch_all(
            conn, f"SELECT event_key, task_id, type, level, text "
                  f"FROM events WHERE task_id IN ({marks}) "
                  f"ORDER BY ts, event_key", whitelist)
        whitelist += [c["call_id"] for c in tools]
        whitelist += [m["call_id"] for m in models]
        whitelist += [e["event_key"] for e in events]
    prompt = _render_prompt(tasks, tools, models, events, whitelist)
    return {
        "session_id": session_id or "",
        "tasks": tasks,
        "tool_calls": tools,
        "model_calls": models,
        "events": events,
        "evidence_ids": whitelist,
        "prompt": prompt,
    }


def _parse_array(text) -> list | None:
    """从模型回复里严格切出一个 JSON 数组；切不出或非法 JSON 返回 None。"""
    if not isinstance(text, str):
        return None
    s = text.strip()
    start, end = s.find("["), s.rfind("]")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(s[start:end + 1])
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, list) else None


def _confidence(value) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, f))


def reflect(conn, chat_fn: Callable[[str], str], *, session_id: str | None = None,
            filters: dict | None = None, limit: int = 20) -> list[dict]:
    """跑一次模型反思：打包证据 → 注入的 chat_fn 生成 JSON → 严格校验 → 落候选。

    返回真正写库的候选行（list[dict]）。以下情形一律不写、返回 []：
    没有可反思的任务、坏 JSON、空数组、条数超过 `MAX_REFLECTION_ITEMS`、
    条目缺 category/title/body、条目引用了白名单外或空的证据 ID。
    """
    bundle = evidence_bundle(conn, session_id=session_id, filters=filters, limit=limit)
    if not bundle["tasks"]:
        return []
    items = _parse_array(chat_fn(bundle["prompt"]))
    if not items or len(items) > MAX_REFLECTION_ITEMS:
        return []
    whitelist = set(bundle["evidence_ids"])
    written: list[dict] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        category = str(it.get("category") or "").strip()
        title = safe_text(it.get("title"), 200).strip()
        body = safe_text(it.get("body"), 500).strip()
        if not category or not title or not body:
            continue
        ev = [str(x).strip() for x in (it.get("evidence") or []) if str(x).strip()]
        if not ev or not set(ev) <= whitelist:
            continue  # 缺证据或伪造证据 ID → 丢弃该条
        written.append(upsert_model_candidate(
            conn, category=category, title=title, body=body,
            confidence=_confidence(it.get("confidence")),
            evidence_ids=ev, session_id=session_id or ""))
    conn.commit()
    return written


def review_lesson(conn, lesson_id: str, status: str) -> dict:
    """人工晋升闸门：把一条 lesson 按 ID 改判 approved/rejected（幂等）。

    重复批准不改写首个 approved_at、不产生第二条文本；改判即盖对应时间戳并清对侧，
    确保「rejected 不复活、promoted.md 只随 approved 重建」的人治纪律。
    """
    if status not in ("approved", "rejected"):
        raise ValueError(f"status must be approved/rejected, got {status!r}")
    row = fetch_one(conn, "SELECT * FROM lessons WHERE lesson_id=?", (lesson_id,))
    if not row:
        raise KeyError(f"lesson not found: {lesson_id}")
    ts = now_iso()
    if status == "approved":
        approved_at = row["approved_at"] or ts
        rejected_at = ""
    else:
        approved_at = ""
        rejected_at = row["rejected_at"] or ts
    conn.execute("UPDATE lessons SET status=?, approved_at=?, rejected_at=?, "
                 "updated_at=? WHERE lesson_id=?",
                 (status, approved_at, rejected_at, ts, lesson_id))
    conn.commit()
    return fetch_one(conn, "SELECT * FROM lessons WHERE lesson_id=?", (lesson_id,))


def promoted_markdown(conn, cap: int = 4000) -> str:
    """从 approved 行重建 promoted.md 正文：只收已批准、相同正文去重、总量受 cap 约束。

    这是「后续 Agent 只注入已批准且总量受限经验」的唯一文本源；rejected / candidate
    一律不进。按置信度降序、创建时间升序稳定排列，保证同一库多次重建结果一致。
    """
    rows = fetch_all(
        conn, "SELECT lesson_id, kind, title, body, pattern, confidence FROM lessons "
              "WHERE status='approved' ORDER BY confidence DESC, created_at ASC")
    seen: set[str] = set()
    lines: list[str] = []
    for r in rows:
        text = safe_text(r["body"] or r["title"] or r["pattern"] or "", 300).strip()
        if not text:
            continue
        key = digest(text)
        if key in seen:
            continue
        seen.add(key)
        kind = r["kind"] or "lesson"
        title = safe_text(r["title"] or r["pattern"] or "", 120).strip()
        lines.append(f"- [{kind}] {title}：{text}" if title and title != text
                     else f"- [{kind}] {text}")
    body = "\n".join(lines)
    if len(body) > cap:
        body = body[:cap]
    return body
