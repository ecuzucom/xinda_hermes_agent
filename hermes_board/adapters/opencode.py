"""OpenCode 适配器：`~/.local/state/opencode/prompt-history.jsonl`。

实测形态：`{"ts": <epoch>, "input": "<提示词>", "model": "<模型>"}`。
原始会话已在一次迁移中丢失（目录悬空），只剩提示词历史——
因此这里只能还原"指令序列"，无法还原工具链；看板会显式标注数据完整度。
"""
from __future__ import annotations

from pathlib import Path

from ..util import iter_jsonl, norm_ts
from .base import Event, SessionDoc, text_event


def parse(path: Path, **kw) -> list[SessionDoc]:
    events: list[Event] = []
    model = ""
    title = ""
    for row in iter_jsonl(path):
        body = str(row.get("input") or row.get("prompt") or "")
        if not body:
            continue
        if not title:
            title = body[:120]
        row_model = str(row.get("model") or "")
        if row_model and not model:
            model = row_model
        events.append(text_event(body, "user", ts=row.get("ts") or row.get("timestamp"),
                                 model=row_model))
    stamps = sorted(e.ts for e in events if e.ts)
    return [SessionDoc(
        session_key=f"opencode:{path.stem}"[:180],
        cli="opencode",
        source_ref=str(path),
        model=model,
        started_at=stamps[0] if stamps else "",
        ended_at=stamps[-1] if stamps else "",
        title=title,
        counts={"events": len(events), "tool_calls": 0, "errors": 0,
                "data_completeness": "prompts_only"},
        events=events,
    )]