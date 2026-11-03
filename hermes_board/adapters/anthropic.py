"""Anthropic 形态适配器：Claude Code（`~/.claude/projects`）与 Qoder-CN（`~/.qoder-cn/projects`）。

实测形态：
- `{"type":"user"|"assistant","message":{"role","content":[...],"model","usage",
  "stop_reason"},"timestamp","sessionId","cwd","gitBranch","uuid","parentUuid",
  "toolUseResult","contextWindow","isSidechain"}`
- content 块：`{"type":"text"}` / `{"type":"tool_use","name","id","input"}` /
  `{"type":"tool_result","tool_use_id","content","is_error"}`
"""
from __future__ import annotations

from pathlib import Path

from ..util import iter_jsonl, norm_ts, text_of
from .base import Event, SessionDoc, text_event, tool_event


def parse(path: Path, cli: str = "claude", **kw) -> list[SessionDoc]:
    events: list[Event] = []
    session_id = ""
    cwd = ""
    branch = ""
    model = ""
    title = ""
    context_window = None
    tool_count = 0
    error_count = 0

    for row in iter_jsonl(path):
        rtype = str(row.get("type") or "")
        ts = row.get("timestamp") or row.get("ts") or ""
        msg = row.get("message")
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or rtype or "")
        content = msg.get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if row.get("sessionId"):
            session_id = str(row.get("sessionId"))
        if row.get("cwd"):
            cwd = str(row.get("cwd"))
        if row.get("gitBranch"):
            branch = str(row.get("gitBranch"))
        if msg.get("model"):
            model = str(msg.get("model"))
        if row.get("contextWindow"):
            context_window = int(row.get("contextWindow") or 0) or None
        if row.get("isSidechain"):
            continue

        plain = text_of([b for b in blocks if b.get("type") == "text"])
        if role == "user" and plain and not title:
            title = plain[:120]
        if role in ("user", "assistant") and plain:
            events.append(text_event(plain, role, ts=ts, model=model,
                                     usage=msg.get("usage"),
                                     context_window=context_window,
                                     finish_reason=str(msg.get("stop_reason") or ""),
                                     is_error=bool(row.get("isError"))))
        for block in blocks:
            btype = str(block.get("type") or "")
            if btype == "tool_use":
                tool_count += 1
                events.append(tool_event(str(block.get("name") or "unknown"),
                                         call_id=str(block.get("id") or ""),
                                         inputs=block.get("input"), ts=norm_ts(ts)))
            elif btype == "tool_result":
                is_error = bool(block.get("is_error"))
                if is_error:
                    error_count += 1
                events.append(tool_event(str(block.get("name") or "unknown"),
                                         call_id=str(block.get("tool_use_id") or ""),
                                         outputs=text_of(block.get("content")),
                                         is_error=is_error, ts=norm_ts(ts)))

    if not session_id:
        session_id = path.stem
    stamps = sorted(e.ts for e in events if e.ts)
    return [SessionDoc(
        session_key=f"{cli}:{session_id}"[:180],
        cli=cli,
        source_ref=str(path),
        project=cwd[:200],
        cwd=cwd[:200],
        branch=branch,
        model=model,
        started_at=stamps[0] if stamps else "",
        ended_at=stamps[-1] if stamps else "",
        title=title,
        counts={"events": len(events), "tool_calls": tool_count, "errors": error_count},
        events=events,
    )]