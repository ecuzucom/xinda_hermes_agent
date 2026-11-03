"""适配器公共结构：统一事件流 + 会话文档 + 工具/用量归一。

所有 CLI 适配器输出同一套结构，派生层因此不必知道各家形态：
- `Event`：一条消息/工具调用/工具结果/模型切换事件。
- `SessionDoc`：一个会话（= 一个 CLI 会话文件或一个 Hermes 会话行）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from ..util import digest, head, norm_ts, safe_text

# 工具类别归一（看板按类别聚合，不按各家原始名字）
TOOL_KINDS = ("shell", "file", "edit", "browser", "mcp", "skill", "other")

_TOOL_KIND_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("shell", ("exec", "shell", "bash", "terminal", "run_command", "command",
               "execute_code", "process", "powershell", "sh")),
    ("edit", ("write", "edit", "apply_patch", "patch", "create_file", "str_replace",
              "write_file", "multiedit")),
    ("file", ("read", "read_file", "view", "cat", "glob", "grep", "ls", "list_dir",
              "search", "codebase_inspect")),
    ("browser", ("browser", "playwright", "chrome", "navigate", "screenshot",
                 "page", "web_")),
    ("mcp", ("mcp", "rosclaw", "infer_switch", "build_test", "session_archive")),
    ("skill", ("skill", "sessions_spawn", "subagent", "task")),
)


def tool_kind(name: str) -> str:
    """工具名 → 类别（大小写不敏感、前缀匹配）。"""
    low = (name or "").lower()
    for kind, keys in _TOOL_KIND_RULES:
        for key in keys:
            if key in low:
                return kind
    return "other"


@dataclass
class Event:
    """一条归一事件。"""
    ts: str = ""
    role: str = ""            # user | assistant | tool | meta
    kind: str = "message"     # message | model_change | tool_call | tool_result
    text: str = ""
    model: str = ""
    provider: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    context_window: int | None = None
    finish_reason: str = ""
    is_error: bool = False
    error_text: str = ""
    tool: dict | None = None  # {id,name,kind,input_digest,input_head,output_digest,exit_code,duration_ms}

    def to_row(self) -> dict:
        return {
            "ts": self.ts,
            "role": self.role,
            "kind": self.kind,
            "text": self.text,
            "model": self.model,
            "provider": self.provider,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "context_window": self.context_window,
            "finish_reason": self.finish_reason,
            "is_error": self.is_error,
            "error_text": self.error_text,
            "tool": self.tool,
        }


@dataclass
class SessionDoc:
    """一个会话的归一结果。"""
    session_key: str
    cli: str
    source_ref: str = ""
    project: str = ""
    cwd: str = ""
    branch: str = ""
    model: str = ""
    started_at: str = ""
    ended_at: str = ""
    status: str = ""
    archived: bool = False
    title: str = ""
    counts: dict = field(default_factory=dict)
    tokens: dict = field(default_factory=dict)
    cost_usd: float | None = None
    events: list[Event] = field(default_factory=list)

    def to_row(self) -> dict:
        return {
            "session_key": self.session_key,
            "cli": self.cli,
            "source_ref": self.source_ref,
            "project": self.project,
            "cwd": self.cwd,
            "branch": self.branch,
            "model": self.model,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "status": self.status,
            "archived": self.archived,
            "title": self.title,
            "counts": self.counts,
            "tokens": self.tokens,
            "cost_usd": self.cost_usd,
        }


def extract_usage(obj: Any) -> tuple[int | None, int | None]:
    """从各家 usage 结构里取 (输入 token, 输出 token)。

    覆盖：OpenClaw {input,output,cacheRead}、Anthropic 系 {input_tokens,output_tokens}、
    OpenAI 系 {prompt_tokens,completion_tokens}、Hermes {input_tokens,output_tokens}。
    取不到就返回 (None, None)——不要用 0 冒充"零 token"。
    """
    if not isinstance(obj, dict):
        return None, None

    def pick(*names: str) -> int | None:
        for name in names:
            val = obj.get(name)
            if isinstance(val, (int, float)) and val >= 0:
                return int(val)
        return None

    inp = pick("input_tokens", "inputTokens", "prompt_tokens", "promptTokens",
               "input", "prompt")
    out = pick("output_tokens", "outputTokens", "completion_tokens",
               "completionTokens", "output", "completion")
    if inp is None and out is None:
        nested = obj.get("usage")
        if isinstance(nested, dict):
            return extract_usage(nested)
    return inp, out


def extract_context_window(obj: Any) -> int | None:
    """上下文窗口长度（部分 CLI 落盘，部分需按模型档案补）。"""
    if not isinstance(obj, dict):
        return None
    for key in ("context_window", "contextWindow", "context_length", "max_context_tokens"):
        val = obj.get(key)
        if isinstance(val, (int, float)) and val > 0:
            return int(val)
    return None


def tool_event(name: str, call_id: str = "", inputs: Any = None, outputs: Any = None,
               is_error: bool = False, exit_code: int | None = None,
               duration_ms: int | None = None, ts: str = "") -> Event:
    """构造一条工具调用/结果事件（入参出参只留指纹与短摘要）。"""
    in_text = inputs if isinstance(inputs, str) else ("" if inputs is None else str(inputs))
    out_text = outputs if isinstance(outputs, str) else ("" if outputs is None else str(outputs))
    return Event(
        ts=ts,
        role="tool",
        kind="tool_result" if outputs is not None else "tool_call",
        text=head(out_text, 200),
        is_error=bool(is_error),
        error_text=head(out_text, 200) if is_error else "",
        tool={
            "id": str(call_id or "")[:64],
            "name": name or "unknown",
            "kind": tool_kind(name),
            "input_digest": digest(in_text) if in_text else "",
            "input_head": head(in_text, 160),
            "output_digest": digest(out_text) if out_text else "",
            "exit_code": exit_code,
            "duration_ms": duration_ms,
        },
    )


def text_event(text: Any, role: str, ts: str = "", model: str = "", provider: str = "",
                usage: Any = None, context_window: int | None = None,
                finish_reason: str = "", is_error: bool = False,
                error_text: Any = "") -> Event:
    """构造一条消息事件（文本已脱敏截断）。"""
    inp, out = extract_usage(usage)
    return Event(
        ts=norm_ts(ts),
        role=role,
        kind="message",
        text=head(text, 400),
        model=model or "",
        provider=provider or "",
        input_tokens=inp,
        output_tokens=out,
        context_window=extract_context_window(usage) or context_window,
        finish_reason=finish_reason or "",
        is_error=bool(is_error),
        error_text=head(error_text, 300) if error_text else "",
    )


def sort_events(events: Iterable[Event]) -> list[Event]:
    """按时间排序；无时间的排在最后但保持相对顺序（稳定排序）。"""
    return sorted(events, key=lambda e: (e.ts == "", e.ts))