"""派生层：SessionDoc 统一事件流 → tasks / tool_calls / model_calls 行。

切分规则（一个会话 = 若干任务轮）：
- 每条 `role=user` 的消息开启一个新任务轮（turn），直到下一条 user 消息。
- 轮内 assistant 消息带 usage → 一条 model_calls；tool_call/tool_result → tool_calls。
- 任务状态：error 事件 → failed；等待人工（needs_human 探测）→ awaiting_human；
  其余按是否有 assistant 回复分 success / interrupted。
- 没有任何 user 消息的会话（纯工具/系统日志）→ 整个会话算一个任务轮。

所有文本在进入行数据前都经过 util.safe_text（脱敏+抹路径+截断）。
"""
from __future__ import annotations

import re
from typing import Any

from .adapters.base import SessionDoc
from .util import digest, head, parse_ts

# 模型调用错误形态（与 issues.py 的归因规则保持同源关键词）
_MODEL_ERROR_RE = re.compile(
    r"(429|rate.?limit|too many requests|overloaded)", re.I)
_MODEL_AUTH_RE = re.compile(r"(401|403|unauthorized|forbidden|invalid.+(key|token))", re.I)
_MODEL_UNAVAIL_RE = re.compile(r"(model .*(not found|unavailable)|no such model|503)", re.I)
_TIMEOUT_RE = re.compile(r"(timeout|timed out|deadline exceeded|context deadline)", re.I)
_TRUNCATED_RE = re.compile(r"\b(length|max_tokens|truncat)\b", re.I)
_HUMAN_RE = re.compile(
    r"(awaiting (human )?(approval|confirmation)|需要人工|人工确认|please (confirm|approve)"
    r"|human review required)", re.I)

# Ollama/本地端点识别：provider 或模型名带这些字样即视为本地推理
_LOCAL_RE = re.compile(r"(ollama|localhost|127\.0\.0\.1|:11434|qwen.*[:\-]\d|llama|deepseek-r1|phi\d?)", re.I)


def _classify_error(text: str) -> str:
    """错误行 error_type 归一（供失败 TopN 与归因使用）。"""
    t = text or ""
    if _MODEL_ERROR_RE.search(t):
        return "rate_limited"
    if _MODEL_AUTH_RE.search(t):
        return "auth_failed"
    if _MODEL_UNAVAIL_RE.search(t):
        return "model_unavailable"
    if _TIMEOUT_RE.search(t):
        return "timeout"
    return "error"


def _turns(doc: SessionDoc) -> list[list]:
    """按 user 消息切轮；无 user 消息则整会话一轮。"""
    events = doc.events
    idxs = [i for i, e in enumerate(events) if e.role == "user"]
    if not idxs:
        return [events] if events else []
    turns: list[list] = []
    for pos, start in enumerate(idxs):
        end = idxs[pos + 1] if pos + 1 < len(idxs) else len(events)
        chunk = events[start:end]
        if pos == 0:
            # 首条 user 之前的系统/前导事件并入第一轮
            chunk = events[:start] + chunk
        turns.append(chunk)
    trailing = events[idxs[-1] + 1:]
    if trailing:
        # 末条 user 之后的响应事件归入末轮（不另起无指令任务轮）
        turns[-1] = turns[-1] + trailing
    return [t for t in turns if t]


def derive(doc: SessionDoc) -> dict[str, list[dict]]:
    """一个会话 → {tasks: [...], tool_calls: [...], model_calls: [...]}（可直接 upsert）。"""
    out: dict[str, list[dict]] = {"tasks": [], "tool_calls": [], "model_calls": []}
    turns = _turns(doc)
    pending_tools: dict[str, dict] = {}   # tool id -> 已发出的 call 行，等结果回填

    for seq, turn in enumerate(turns, 1):
        task_id = f"{doc.session_key}#{seq}"
        user_ev = next((e for e in turn if e.role == "user"), None)
        assist = [e for e in turn if e.role == "assistant"]
        errs = [e for e in turn if e.is_error]
        err_text = ""
        if errs:
            last = errs[-1]
            err_text = last.error_text or last.text or ""
        stamps = sorted(e.ts for e in turn if e.ts)

        status = "success"
        if errs:
            status = "failed"
        elif assist and _HUMAN_RE.search(assist[-1].text or ""):
            status = "awaiting_human"
        elif not assist:
            status = "interrupted"
        if status == "failed" and errs and _TIMEOUT_RE.search(err_text):
            status = "timeout"

        instruction = (user_ev.text if user_ev else doc.title) or ""
        in_tok = sum(e.input_tokens or 0 for e in assist)
        out_tok = sum(e.output_tokens or 0 for e in assist)
        tool_rows = []
        model_rows = []
        continuation = sum(1 for e in turn
                           if e.role == "user" and (e.text or "").strip() in
                           ("继续", "continue", "go on", "keep going"))

        for e in turn:
            if e.tool:
                tid = e.tool.get("id") or ""
                key = f"{task_id}:{tid or digest(str(e.tool))}"
                if e.kind == "tool_call" and tid:
                    row = {
                        "call_id": key[:180], "task_id": task_id,
                        "session_key": doc.session_key, "cli": doc.cli,
                        "tool_name": e.tool.get("name", "unknown"),
                        "tool_kind": e.tool.get("kind", "other"),
                        "call_ref": tid[:64],
                        "input_digest": e.tool.get("input_digest", ""),
                        "input_head": e.tool.get("input_head", ""),
                        "output_digest": "", "exit_code": None,
                        "duration_ms": None, "is_error": 0, "error_type": "",
                        "ts": e.ts,
                    }
                    pending_tools[tid] = row
                    tool_rows.append(row)
                else:  # tool_result（或无 id 的独立事件）
                    prev = pending_tools.pop(tid, None) if tid else None
                    row = prev or {
                        "call_id": key[:180], "task_id": task_id,
                        "session_key": doc.session_key, "cli": doc.cli,
                        "tool_name": e.tool.get("name", "unknown"),
                        "tool_kind": e.tool.get("kind", "other"),
                        "call_ref": tid[:64], "input_digest": "", "input_head": "",
                        "output_digest": "", "exit_code": None, "duration_ms": None,
                        "is_error": 0, "error_type": "", "ts": e.ts,
                    }
                    row["output_digest"] = e.tool.get("output_digest", "")
                    ec = e.tool.get("exit_code")
                    row["exit_code"] = ec if isinstance(ec, int) else None
                    row["duration_ms"] = e.tool.get("duration_ms")
                    bad = bool(e.is_error) or (isinstance(ec, int) and ec != 0)
                    row["is_error"] = 1 if bad else 0
                    row["error_type"] = _classify_error(e.error_text) if bad else ""
                    if not stamps and e.ts:
                        stamps = [e.ts]
                    tool_rows.append(row)
            if e.role == "assistant" and (e.input_tokens or e.output_tokens or e.model):
                kind = "local" if _LOCAL_RE.search(f"{e.provider} {e.model}") else "cloud"
                err_type = _classify_error(e.error_text) if e.is_error else ""
                model_rows.append({
                    "call_id": f"{task_id}:m{len(model_rows)}"[:180],
                    "task_id": task_id, "session_key": doc.session_key,
                    "cli": doc.cli, "provider": e.provider or "unknown",
                    "model": e.model or doc.model or "unknown",
                    "endpoint_kind": kind, "ts": e.ts,
                    "duration_ms": None,
                    "input_tokens": e.input_tokens, "output_tokens": e.output_tokens,
                    "context_window": e.context_window, "max_output": None,
                    "finish_reason": e.finish_reason or "",
                    "http_status": None, "error_type": err_type,
                    "api_calls": 1, "estimated": 0,
                })
        # 截断检测：finish_reason=length 记为 truncated 而非普通错误
        for m in model_rows:
            if _TRUNCATED_RE.search(m["finish_reason"] or "") and not m["error_type"]:
                m["error_type"] = "truncated"

        dur = None
        if len(stamps) >= 2:
            a, b = parse_ts(stamps[0]), parse_ts(stamps[-1])
            if b >= a > 0:
                dur = int((b - a) * 1000)

        err_sig = ""
        if errs:
            err_sig = digest(f"{doc.cli}:{_classify_error(err_text)}:{head(err_text, 80)}")

        out["tasks"].append({
            "task_id": task_id[:180], "session_key": doc.session_key, "cli": doc.cli,
            "seq": seq,
            "instruction_digest": digest(instruction),
            "instruction_head": head(instruction, 160),
            "started_at": stamps[0] if stamps else "",
            "ended_at": stamps[-1] if stamps else "",
            "duration_ms": dur, "status": status,
            "error_type": _classify_error(err_text) if errs else "",
            "error_fingerprint": err_sig,
            "needs_human": 1 if status == "awaiting_human" else 0,
            "input_tokens": in_tok, "output_tokens": out_tok,
            "tool_count": len({r["call_id"]: r for r in tool_rows}),
            "model_count": len(model_rows),
            "error_count": len(errs), "continuation_count": continuation,
            "archived": 1 if doc.archived else 0,
        })
        # call/result 同 id 只留一行（后写含结果字段覆盖只有入参的行）
        out["tool_calls"].extend({r["call_id"]: r for r in tool_rows}.values())
        out["model_calls"].extend(model_rows)

    return out
