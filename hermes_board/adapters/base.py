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

# 事件类别归一。前四种是转录型源（jsonl 会话）就能给出的；后五种只有事件流源
# （segments：qoder-cn / oagent 的遥测 JSONL）才有，用来支撑权限等待、上下文压缩、
# 循环不收敛这类深挖分析。
EVENT_KINDS = ("message", "model_change", "model_request", "tool_call", "tool_result",
               "permission", "compression", "lifecycle", "error")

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
    """一条归一事件。

    前 13 个字段是转录型源（各家会话 jsonl）就能填满的最小集；`seq` 之后是事件流源
    （segments）才有的关联维度与细节袋。派生层对两类源用同一套代码，缺的字段留空即可。
    """
    ts: str = ""
    role: str = ""            # user | assistant | tool | meta
    kind: str = "message"     # 取值见 EVENT_KINDS
    text: str = ""
    model: str = ""
    provider: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    context_window: int | None = None
    finish_reason: str = ""
    is_error: bool = False
    error_text: str = ""
    # {id,name,kind,input_digest,input_head,output_digest,exit_code,duration_ms}
    # 事件流源还会补：status,aborted,input_bytes,output_chars,output_bytes,err_text,
    #                 cwd,shell_type,is_mcp,finished_at
    tool: dict | None = None

    # —— 事件流源（segments）的关联维度：精确切轮与工具链归并就靠这四个 id ——
    seq: int | None = None
    level: str = ""           # info | warn | error
    type: str = ""            # 原始事件类型，如 tool.execution.finished
    # 版本化信封（oagent.events.v1）：有 event_id 时以其派生稳定 event_key。
    schema_version: str = ""
    event_id: str = ""
    turn_id: str = ""
    loop_id: str = ""
    request_id: str = ""
    call_ref: str = ""        # tool_call_id
    status_code: int | None = None
    duration_ms: int | None = None
    # 结构化细节袋，按事件类型取用（派生层不做文本正则，只读这里的键）：
    #   model.response.completed  {stop_reason,cache_read,cache_write,attempt,truncated,
    #                              empty_body,endpoint,remote}
    #   model.request.*           {request_index,request_message_count,tool_schema_count,
    #                              max_attempts,retryable,will_retry,aborted,error_code,
    #                              error_message,error_chain}
    #     error_chain 是根因链留档，**不参与归因**：归因只看 error_text（顶层文案），
    #     否则链条末端的 ETIMEOUT 会把网络故障判成任务超时。
    #   loop.iteration.finished   {reason,tool_use_count,error_tool_result_count}
    #   turn.finished             {reason,num_turns,answer}
    #   compression.progress      {stage,trigger,tokens_before}
    req: dict | None = None
    # 权限细节：{ask,tool_name,source,allowed,behavior,wait_ms}
    # requested 只有 ask/tool_name（source/allowed 要等 resolved 才有），配对靠 call_ref。
    perm: dict | None = None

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
            "seq": self.seq,
            "level": self.level,
            "type": self.type,
            "schema_version": self.schema_version,
            "event_id": self.event_id,
            "turn_id": self.turn_id,
            "loop_id": self.loop_id,
            "request_id": self.request_id,
            "call_ref": self.call_ref,
            "status_code": self.status_code,
            "duration_ms": self.duration_ms,
            "req": self.req,
            "perm": self.perm,
        }


@dataclass
class SessionDoc:
    """一个会话的归一结果。

    对事件流源，一个 run 文件 = 一个 SessionDoc（`run_id` 落到列里，`session_id`
    用来把同一会话的多个 run 归组）——这样一个文件的解析结果自洽，不需要跨文件聚合。
    """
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
    # —— 事件流源补齐的会话维度 ——
    provider: str = ""
    session_id: str = ""
    run_id: str = ""
    permission_mode: str = ""
    cli_version: str = ""
    ctx_len: int | None = None
    is_subagent: bool = False
    restored: bool = False
    last_event_at: str = ""
    prompt_summary: str = ""
    output_summary: str = ""
    tool_trace: str = ""
    # run 生命周期（仅事件流源）：run.started/heartbeat/finished 归一成一行。
    run_data: dict = field(default_factory=dict)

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
            "provider": self.provider,
            "session_id": self.session_id,
            "run_id": self.run_id,
            "permission_mode": self.permission_mode,
            "cli_version": self.cli_version,
            "ctx_len": self.ctx_len,
            "is_subagent": self.is_subagent,
            "restored": self.restored,
            "last_event_at": self.last_event_at,
            "prompt_summary": self.prompt_summary,
            "output_summary": self.output_summary,
            "tool_trace": self.tool_trace,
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
               duration_ms: int | None = None, ts: str = "",
               extra: dict | None = None) -> Event:
    """构造一条工具调用/结果事件（入参出参只留指纹与短摘要）。

    `extra` 直接并进 tool 字典，给事件流源补 status/aborted/output_chars/cwd/
    shell_type/is_mcp/finished_at 这类细节——派生层按需取，取不到就是 None。
    """
    in_text = inputs if isinstance(inputs, str) else ("" if inputs is None else str(inputs))
    out_text = outputs if isinstance(outputs, str) else ("" if outputs is None else str(outputs))
    tool = {
        "id": str(call_id or "")[:64],
        "name": name or "unknown",
        "kind": tool_kind(name),
        "input_digest": digest(in_text) if in_text else "",
        "input_head": head(in_text, 160),
        "output_digest": digest(out_text) if out_text else "",
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        # 体量默认按已截断文本算：够做「大输出」判定，又不假装知道原始字节数
        "input_bytes": len(in_text.encode("utf-8", "replace")) if in_text else None,
        "output_chars": len(out_text) if out_text else None,
    }
    if extra:
        tool.update(extra)
    return Event(
        ts=ts,
        role="tool",
        kind="tool_result" if outputs is not None else "tool_call",
        text=head(out_text, 200),
        is_error=bool(is_error),
        error_text=head(out_text, 200) if is_error else "",
        duration_ms=duration_ms,
        call_ref=str(call_id or "")[:64],
        tool=tool,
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