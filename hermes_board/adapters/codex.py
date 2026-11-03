"""Codex CLI 适配器：`~/.codex/sessions/**/*.jsonl` 与 `~/.codex/history.jsonl`。

实测形态（`type` + `payload`）：
- `session_meta`   —— 会话元信息（cwd / id / originator 等）
- `event_msg`      —— `user_message` / `agent_message` / `error` / `stream_error`
- `response_item`  —— `message` / `function_call` / `function_call_output` / `reasoning`
"""
from __future__ import annotations

from pathlib import Path

from ..util import iter_jsonl, norm_ts, text_of
from .base import Event, SessionDoc, text_event, tool_event

_ERROR_TYPES = ("error", "stream_error", "turn_aborted", "task_failed")


def parse(path: Path, **kw) -> list[SessionDoc]:
    session_id = path.stem
    events: list[Event] = []
    cwd = ""
    model = ""
    title = ""
    tool_count = 0
    error_count = 0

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
                if body and not title:
                    title = body[:120]
                events.append(text_event(body, "user", ts=ts))
            elif ptype == "agent_message":
                events.append(text_event(payload.get("message"), "assistant", ts=ts))
            elif ptype in _ERROR_TYPES:
                error_count += 1
                events.append(text_event(payload.get("message"), "assistant", ts=ts,
                                         is_error=True,
                                         error_text=str(payload.get("message") or ptype)))
            continue

        if rtype == "response_item":
            if ptype == "message":
                role = str(payload.get("role") or "")
                body = text_of(payload.get("content"))
                if role == "user":
                    if body and not title:
                        title = body[:120]
                    events.append(text_event(body, "user", ts=ts))
                elif role == "assistant":
                    events.append(text_event(body, "assistant", ts=ts,
                                             model=str(payload.get("model") or ""),
                                             usage=payload.get("usage")))
            elif ptype == "function_call":
                tool_count += 1
                events.append(tool_event(str(payload.get("name") or "unknown"),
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
                events.append(tool_event(str(payload.get("name") or "unknown"),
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
        events=events,
    )]