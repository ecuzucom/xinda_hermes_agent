"""OpenClaw 会话适配器：`~/.openclaw/agents/<agent>/sessions/*.jsonl*`。

实测形态：
- `{"type":"model_change","provider":...,"modelId":...}` —— 模型切换。
- `{"type":"message","message":{"role":...,"model":...,"provider":...,"usage":...,
   "content":[{"type":"text"|"toolCall"|"toolResult",...}],"stopReason":...,
   "errorMessage":...,"toolName":...,"toolCallId":...}}`
- reset/delete 后的会话文件会改名（`*.jsonl.deleted.*`），历史没丢，只是改了名——
  因此扫描用 `*.jsonl*` 且保留 archived 标记。
"""
from __future__ import annotations

from pathlib import Path

from ..util import iter_jsonl, norm_ts, text_of
from .base import Event, SessionDoc, text_event, tool_event


def _blocks(content) -> list[dict]:
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def parse(path: Path, **kw) -> list[SessionDoc]:
    agent_name = path.parent.parent.name if path.parent.parent.name else "agent"
    session_key = f"openclaw:{agent_name}:{path.name}"[:180]
    events: list[Event] = []
    models: set[str] = set()
    tool_count = 0
    error_count = 0
    first_ts = last_ts = ""
    title = ""
    archived = ".deleted." in path.name or ".reset." in path.name

    for row in iter_jsonl(path):
        rtype = row.get("type")
        ts = row.get("timestamp") or row.get("ts") or ""
        if rtype == "model_change":
            provider = str(row.get("provider") or "")
            model = str(row.get("modelId") or "")
            if model:
                models.add(f"{provider}/{model}" if provider else model)
            events.append(Event(ts=norm_ts(ts), role="meta", kind="model_change",
                                model=model, provider=provider, text="model_change"))
            continue
        msg = row.get("message")
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        model = str(msg.get("model") or "")
        provider = str(msg.get("provider") or "")
        if model:
            models.add(f"{provider}/{model}" if provider else model)
        content = msg.get("content")
        stop = str(msg.get("stopReason") or "")
        error_message = msg.get("errorMessage")
        is_error = bool(error_message) or stop == "error"

        if role in ("user", "assistant"):
            plain = text_of([b for b in _blocks(content) if b.get("type") == "text"])
            if role == "user" and plain and not title:
                title = plain[:120]
            events.append(text_event(plain, role, ts=ts, model=model, provider=provider,
                                     usage=msg.get("usage"), finish_reason=stop,
                                     is_error=is_error, error_text=error_message or ""))
        for block in _blocks(content):
            btype = str(block.get("type") or "")
            if btype in ("toolCall", "tool_use", "toolUse"):
                tool_count += 1
                events.append(tool_event(str(block.get("name") or "unknown"),
                                         call_id=str(block.get("id") or block.get("toolCallId") or ""),
                                         inputs=block.get("arguments") or block.get("input"),
                                         ts=norm_ts(ts)))
            elif btype in ("toolResult", "tool_result"):
                block_error = bool(block.get("isError"))
                if block_error:
                    error_count += 1
                events.append(tool_event(str(msg.get("toolName") or block.get("toolName") or "unknown"),
                                         call_id=str(block.get("toolCallId") or ""),
                                         outputs=text_of(block.get("content")),
                                         is_error=block_error, ts=norm_ts(ts)))
        if role in ("toolResult", "tool"):
            block_error = bool(msg.get("isError"))
            if block_error:
                error_count += 1
            events.append(tool_event(str(msg.get("toolName") or "unknown"),
                                     call_id=str(msg.get("toolCallId") or ""),
                                     outputs=text_of(content),
                                     is_error=block_error, ts=norm_ts(ts)))

    if events:
        stamps = sorted(e.ts for e in events if e.ts)
        first_ts, last_ts = (stamps[0], stamps[-1]) if stamps else ("", "")
    model_name = next(iter(sorted(models))) if models else ""
    return [SessionDoc(
        session_key=session_key,
        cli="openclaw",
        source_ref=str(path),
        model=model_name,
        started_at=first_ts,
        ended_at=last_ts,
        archived=archived,
        title=title,
        counts={"events": len(events), "tool_calls": tool_count, "errors": error_count},
        events=events,
    )]