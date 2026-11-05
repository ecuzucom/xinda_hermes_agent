"""Codex CLI 适配器：`~/.codex/sessions/**/*.jsonl` 与 `~/.codex/history.jsonl`。

实测形态（`type` + `payload`）：
- `session_meta`   —— 会话元信息（cwd / id / originator 等）
- `event_msg`      —— `user_message` / `agent_message` / `error` / `stream_error`
                     / `task_complete` / `item_completed` / `token_count`
- `response_item`  —— `message` / `function_call` / `function_call_output` / `reasoning`

轮次边界只认真实用户提示：codex 把 `# AGENTS.md instructions` 与
`<environment_context>` 注入块也写成 role=user，而派生层按 role==user 切轮，
一条真提示于是会被切成多个空轮，空轮没有终态信号就被判成 interrupted（2026-11-05
实测 170 个文件 506/555 命中此路径）。同一条提示还在 `event_msg/user_message` 与
`response_item/message(role=user)` 各记一次，因此相邻同文只算一轮。
"""
from __future__ import annotations

from pathlib import Path

from ..util import iter_jsonl, norm_ts, text_of
from .base import (Event, SessionDoc, extract_context_window, text_event,
                   tool_event)

_ERROR_TYPES = ("error", "stream_error", "turn_aborted", "task_failed")

# codex 注入给模型的上下文库，形态上是 role=user 但不是用户轮次
_INJECTED_PREFIXES = ("# agents.md instructions", "<environment_context>",
                      "<user_instructions>", "<turn_context>", "<permissions")


def _is_injected(text: str) -> bool:
    head = (text or "").lstrip().lower()[:60]
    return any(head.startswith(p) for p in _INJECTED_PREFIXES)


def parse(path: Path, **kw) -> list[SessionDoc]:
    session_id = path.stem
    events: list[Event] = []
    cwd = ""
    model = ""
    title = ""
    tool_count = 0
    error_count = 0
    last_user = ""

    def push(ev: Event | None, is_user: bool = False) -> None:
        nonlocal last_user
        if ev is None:
            return
        events.append(ev)
        last_user = last_user if is_user else ""

    def user_event(body: str, ts: str) -> Event | None:
        """真实用户提示成轮；注入块降级为 meta，相邻同文的重复只算一次。"""
        nonlocal last_user
        if _is_injected(body):
            return text_event(body, "meta", ts=ts)
        norm = (body or "").strip()
        if norm and norm == last_user:
            return None
        last_user = norm
        return text_event(body, "user", ts=ts)

    for row in iter_jsonl(path):
        rtype = str(row.get("type") or "")
        ts = row.get("timestamp") or row.get("ts") or ""
        payload = row.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        ptype = str(payload.get("type") or "")

        if rtype == "session_meta":
            cwd = str(payload.get("cwd") or payload.get("workspace") or "")
            model = str(payload.get("model") or payload.get("model_provider") or "")
            session_id = str(payload.get("id") or session_id)
            continue

        if rtype == "event_msg":
            if ptype == "user_message":
                body = str(payload.get("message") or "")
                if body and not title and not _is_injected(body):
                    title = body[:120]
                push(user_event(body, ts), is_user=True)
            elif ptype == "agent_message":
                push(text_event(payload.get("message"), "assistant", ts=ts,
                                model=model))
            elif ptype == "item_completed":
                item = payload.get("item")
                if isinstance(item, dict) and str(item.get("type") or "") == "AgentMessage":
                    push(text_event(text_of(item.get("content")), "assistant",
                                    ts=ts, model=model))
            elif ptype == "task_complete":
                # codex 的轮次收尾信号；派生层认 turn.finished，且它属于留档事件类型
                push(Event(ts=norm_ts(ts), role="meta", kind="lifecycle",
                           type="turn.finished",
                           req={"reason": "end_turn",
                                "answer": str(payload.get("last_agent_message") or "")}))
            elif ptype == "token_count":
                info = payload.get("info")
                if isinstance(info, dict):
                    usage = info.get("last_token_usage") or info.get("total_token_usage")
                    if isinstance(usage, dict):
                        push(Event(
                            ts=norm_ts(ts), role="assistant", kind="model_request",
                            model=model,
                            input_tokens=usage.get("input_tokens"),
                            output_tokens=usage.get("output_tokens"),
                            context_window=(info.get("model_context_window")
                                            or extract_context_window(info))))
            elif ptype in _ERROR_TYPES:
                error_count += 1
                push(text_event(payload.get("message"), "assistant", ts=ts,
                               is_error=True,
                               error_text=str(payload.get("message") or ptype)))
            continue

        if rtype == "response_item":
            if ptype == "message":
                role = str(payload.get("role") or "")
                body = text_of(payload.get("content"))
                if role == "user":
                    if body and not title and not _is_injected(body):
                        title = body[:120]
                    push(user_event(body, ts), is_user=True)
                elif role == "assistant":
                    push(text_event(body, "assistant", ts=ts,
                                    model=str(payload.get("model") or model),
                                    usage=payload.get("usage")))
            elif ptype == "function_call":
                tool_count += 1
                push(tool_event(str(payload.get("name") or "unknown"),
                                call_id=str(payload.get("call_id") or ""),
                                inputs=payload.get("arguments"),
                                ts=norm_ts(ts)))
            elif ptype == "function_call_output":
                out = payload.get("output")
                is_error = False
                exit_code = None
                if isinstance(out, dict):
                    exit_code = out.get("exit_code")
                    is_error = exit_code not in (None, 0)
                    out = out.get("content") or out.get("output") or ""
                out_text = out if isinstance(out, str) else text_of(out)
                if is_error:
                    error_count += 1
                push(tool_event(str(payload.get("name") or "unknown"),
                                call_id=str(payload.get("call_id") or ""),
                                outputs=out_text, is_error=is_error,
                                exit_code=exit_code if isinstance(exit_code, int) else None,
                                ts=norm_ts(ts)))
            continue

    stamps = sorted(e.ts for e in events if e.ts)
    return [SessionDoc(
        session_key=f"codex:{session_id}"[:180],
        cli="codex",
        source_ref=str(path),
        project=cwd[:200],
        cwd=cwd[:200],
        model=model,
        started_at=stamps[0] if stamps else "",
        ended_at=stamps[-1] if stamps else "",
        title=title,
        counts={"events": len(events), "tool_calls": tool_count, "errors": error_count},
        events=events)]
