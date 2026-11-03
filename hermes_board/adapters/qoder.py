"""Qoder-CN 适配器：`~/.qoder-cn/cache/projects/*/conversation-history/*/*.jsonl`。

实测形态（顶层 role，非 type+sessionId 包装）：
- `{"role":"user"|"assistant","message":{"content":[{"type":"text","text":...} | str]}}`
- 无时间戳/usage 落盘 → 数据完整度标 `prompts_only`，时间按文件 mtime 兜底。
"""
from __future__ import annotations

import time
from pathlib import Path

from ..util import iter_jsonl, text_of
from .base import Event, SessionDoc, text_event


def parse(path: Path, cli: str = "qoder-cn", **kw) -> list[SessionDoc]:
    events: list[Event] = []
    title = ""
    for row in iter_jsonl(path):
        role = str(row.get("role") or "")
        msg = row.get("message")
        content = msg.get("content") if isinstance(msg, dict) else row.get("content")
        body = text_of(content)
        if not body or role not in ("user", "assistant"):
            continue
        if role == "user" and not title:
            title = body[:120]
        events.append(text_event(body, role))

    # 该形态不落时间：用文件 mtime 做单点兜底（只给首尾，不伪造中间时序）
    try:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(path.stat().st_mtime))
    except OSError:
        stamp = ""
    if events:
        events[0].ts = stamp
        events[-1].ts = stamp
    return [SessionDoc(
        session_key=f"{cli}:{path.stem}"[:180],
        cli=cli,
        source_ref=str(path),
        started_at=stamp,
        ended_at=stamp,
        title=title,
        counts={"events": len(events), "tool_calls": 0, "errors": 0,
                "data_completeness": "prompts_only"},
        events=events,
    )]
