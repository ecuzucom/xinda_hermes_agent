"""事件流适配器：qoder-cn / oagent 的遥测 segments JSONL → SessionDoc。

源布局（两家一致）：
    <root>/logs/sessions/<project_id>/<session_id>/segments/<run_id>.jsonl
每行一条事件：`{ts, seq, level, type, turn_id?, loop_id?, request_id?,
tool_call_id?, data}`。

为什么这类源要单独一个适配器
    转录型源（各家会话 jsonl）只有「谁说了什么」，任务轮次得靠 user 消息去猜；
    事件流源自带 `turn_id` / `loop_id` / `request_id` / `tool_call_id` 四个关联 id，
    还带权限、压缩、重试这些**过程**信号。用它就能把八态、工具链耗时、人工等待、
    循环不收敛算准，而不是靠文本关键词碰运气。派生层因此按 `turn_id` 精确切轮。

一个 run 文件 = 一个 SessionDoc：解析结果自洽，不需要跨文件聚合；同一会话的多个
run 靠 `session_id` 列归组。

安全口径：源只读；所有落库文本经 util.safe_text（脱敏 + 抹路径 + 截断）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from ..util import digest, head, iter_jsonl, norm_ts, parse_ts, safe_text
from .base import Event, SessionDoc, tool_kind

# data 里可能夹带原文的键：命令、参数、报错、提示词。一律 safe_text 后再落库。
_TEXT_KEYS = ("command", "error", "error_message", "ask_message", "text_preview",
              "summary", "answer", "output", "text")

# 一个 run 最多读多少条事件：防止异常膨胀的日志把采集拖死。
MAX_EVENTS_PER_RUN = 20000


class _Ctx:
    """单次解析的可变上下文：会话维度 + 计数器 + 工具调用暂存。"""

    def __init__(self, cli: str, project: str, session_id: str, run_id: str,
                 source_ref: str):
        self.cli = cli
        self.project = project
        self.session_id = session_id
        self.run_id = run_id
        self.source_ref = source_ref
        self.events: list[Event] = []
        # tool_call_id -> 累积字段（requested/started/finished 分三条事件到达）
        self.pending: dict[str, dict] = {}
        self.cwd = ""
        self.model = ""
        self.provider = ""
        self.permission_mode = ""
        self.cli_version = ""
        self.ctx_len: int | None = None
        self.restored = False
        self.is_subagent = False
        self.counts = {"events": 0, "tool_calls": 0, "tool_errors": 0, "api_calls": 0,
                       "model_fails": 0, "compressions": 0, "loops": 0, "turns": 0,
                       "permissions": 0, "human_permissions": 0, "errors": 0}
        self.tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        self.turn_reasons: list[str] = []
        self.turn_statuses: list[str] = []
        self.human_wait_ms = 0.0
        self.tokens_before_compact = 0
        self.first_prompt = ""
        self.last_answer = ""
        self.tool_names: list[str] = []
        # run 生命周期：run.started/heartbeat/finished 归一成 run_data 一行。
        self.run_data: dict = {}


def _clean(data: Any) -> dict:
    """data 字典：文本键脱敏截断，其余原样保留。"""
    if not isinstance(data, dict):
        return {}
    out = dict(data)
    for key in _TEXT_KEYS:
        if key in out and out[key] is not None:
            out[key] = safe_text(out[key], 400)
    return out


def _int(val: Any) -> int | None:
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, (int, float)):
        return int(val)
    return None


def _ms(val: Any) -> int | None:
    """duration_ms 直取；ollama 的 *_duration 是纳秒，超过 1e7 视为纳秒换算。"""
    n = _int(val)
    if n is None:
        return None
    return int(n / 1_000_000) if n > 10_000_000 else n


def _base(rec: dict, kind: str, role: str = "meta", **kw: Any) -> Event:
    """所有事件共有的关联维度（ts/seq/level/type/四个 id + v1 信封）。"""
    return Event(
        ts=norm_ts(rec.get("ts")),
        seq=_int(rec.get("seq")),
        level=str(rec.get("level") or ""),
        type=str(rec.get("type") or ""),
        schema_version=str(rec.get("schema_version") or ""),
        event_id=str(rec.get("event_id") or ""),
        turn_id=str(rec.get("turn_id") or ""),
        loop_id=str(rec.get("loop_id") or ""),
        request_id=str(rec.get("request_id") or ""),
        call_ref=str(rec.get("tool_call_id") or ""),
        role=role,
        kind=kind,
        **kw,
    )


# ── 各事件类型的处理 ────────────────────────────────────────────────


def _on_session_config(rec: dict, d: dict, c: _Ctx) -> None:
    c.cwd = safe_text(d.get("project_root") or d.get("target_dir"), 200)
    c.model = str(d.get("model") or c.model)
    c.permission_mode = str(d.get("permission_mode") or "")
    c.is_subagent = bool(d.get("is_subagent"))
    c.events.append(_base(rec, "lifecycle", text="session.config.loaded"))


def _on_session_phase(rec: dict, d: dict, c: _Ctx) -> None:
    c.session_id = str(d.get("session_id") or c.session_id)
    c.run_id = str(d.get("run_id") or c.run_id)
    c.cli_version = str(d.get("version") or "")
    c.cwd = safe_text(d.get("cwd") or c.cwd, 200)
    if d.get("phase") == "resume":
        c.restored = True
    c.events.append(_base(rec, "lifecycle", text=f"phase={d.get('phase')} "
                                       f"success={d.get('success')}"))


def _on_turn_started(rec: dict, d: dict, c: _Ctx) -> None:
    c.counts["turns"] += 1
    c.model = str(d.get("model") or c.model)
    c.is_subagent = c.is_subagent or bool(d.get("is_subagent"))
    c.events.append(_base(rec, "lifecycle", model=str(d.get("model") or ""),
                req={"task_type": str(d.get("task_type") or ""),
                     "prompt_profile": str(d.get("prompt_profile") or "")},
                text=f"prompt_length={d.get('prompt_length')} "
                     f"history_length={d.get('history_length')}"))


def _on_prompt(rec: dict, d: dict, c: _Ctx) -> None:
    text = safe_text(d.get("text_preview"), 400)
    if text and not c.first_prompt:
        c.first_prompt = text
    # role=user：转录型源靠它切轮；事件流源有 turn_id，但保留 user 事件才能让
    # 任务的 instruction_head 有内容可显示。
    c.events.append(_base(rec, "message", role="user", text=text))


def _on_loop_started(rec: dict, d: dict, c: _Ctx) -> None:
    c.counts["loops"] += 1
    c.events.append(_base(rec, "lifecycle", text=f"request_index={d.get('request_index')}"))


def _on_loop_finished(rec: dict, d: dict, c: _Ctx) -> None:
    reason = str(d.get("reason") or "")
    err_count = _int(d.get("error_tool_result_count")) or 0
    # empty_response 是模型侧缺陷，必须记成错误事件，否则「空响应」这类问题永远统计不到
    is_err = reason == "empty_response" or err_count > 0
    if is_err:
        c.counts["errors"] += 1
    c.events.append(_base(rec, "lifecycle", is_error=is_err,
                error_text="empty_response: 模型返回空响应" if reason == "empty_response" else "",
                # reason/err_count 走结构化字段：派生层要按「循环为何收尾」统计，
                # 从 text 里正则抠数字既脆又会在文案调整时静默失真。
                req={"reason": reason, "error_tool_result_count": err_count,
                     "tool_use_count": _int(d.get("tool_use_count"))},
                text=f"reason={reason} tools={d.get('tool_use_count')} "
                     f"err={err_count}"))


def _on_model_request(rec: dict, d: dict, c: _Ctx) -> None:
    c.counts["api_calls"] += 1
    c.events.append(_base(rec, "lifecycle", model=str(d.get("model") or ""),
                req={"request_index": _int(d.get("request_index")),
                     "tool_schema_count": _int(d.get("tool_schema_count")),
                     "request_message_count": _int(d.get("request_message_count"))},
                text="model.request.started"))


def _on_model_response(rec: dict, d: dict, c: _Ctx) -> None:
    inp = _int(d.get("input_tokens")) or 0
    out = _int(d.get("output_tokens")) or 0
    cache_r = _int(d.get("cache_read_input_tokens")) or 0
    cache_w = _int(d.get("cache_creation_input_tokens")) or 0
    c.tokens["input"] += inp
    c.tokens["output"] += out
    c.tokens["cache_read"] += cache_r
    c.tokens["cache_write"] += cache_w
    c.provider = str(d.get("provider") or c.provider)
    c.model = str(d.get("model") or c.model)
    stop = str(d.get("stop_reason") or "")
    dur = _ms(d.get("total_duration")) or _int(d.get("duration_ms"))
    truncated = stop in ("length", "max_tokens")
    c.events.append(_base(rec, "model_request", role="assistant",
                model=str(d.get("model") or ""), provider=str(d.get("provider") or ""),
                input_tokens=inp or None, output_tokens=out or None,
                finish_reason=stop, duration_ms=dur,
                is_error=truncated,
                error_text="truncated_output: finish_reason=length" if truncated else "",
                req={"stop_reason": stop, "cache_read": cache_r, "cache_write": cache_w,
                     "attempt": _int(d.get("attempts")), "truncated": int(truncated),
                     "empty_body": int(not out and not stop),
                     "endpoint": "chat", "remote": "local" if c.provider == "ollama" else ""},
                text=head(stop, 60)))


def _cause_chain(d: dict) -> str:
    """把 error_cause_chain 压成一行「外层 <- 内层」的根因链。

    顶层 error_message 常常只是包装文案（实测形如 "Network attempt failed at
    unknown"），真根因写在链条末端。整条链原样入库既占地方又会在中途被截断、读不出
    结论，所以每层只留 name/message/code，顺序不变，再统一脱敏截断。
    """
    chain = d.get("error_cause_chain")
    if not isinstance(chain, list):
        return ""
    levels: list[str] = []
    for item in chain:
        if not isinstance(item, dict):
            continue
        parts = [str(item.get("name") or ""), str(item.get("message") or ""),
                 str(item.get("code") or "")]
        level = ": ".join(p for p in parts if p)
        if level:
            levels.append(level)
    return safe_text(" <- ".join(levels), 300)


def _on_model_attempt_failed(rec: dict, d: dict, c: _Ctx) -> None:
    c.counts["model_fails"] += 1
    c.counts["errors"] += 1
    msg = safe_text(d.get("error_message"), 300)
    status = _int(d.get("status"))
    c.events.append(_base(rec, "model_request", role="assistant", is_error=True,
                error_text=msg, status_code=status,
                model=str(d.get("model") or c.model),
                duration_ms=_int(d.get("duration_ms")),
                req={"request_index": _int(d.get("request_index")),
                     "attempt": _int(d.get("attempt")),
                     "max_attempts": _int(d.get("max_attempts")),
                     "retryable": _int(d.get("retryable")),
                     "will_retry": _int(d.get("will_retry")),
                     "aborted": _int(d.get("aborted")),
                     "error_code": str(d.get("error_name") or ""),
                     # error_text 只放顶层文案：归因按顶层判，链条进 error_chain 留档。
                     # 把根因抬进 error_text 会让 classify_error 判成链条末端那一类
                     # （DNS 的 ETIMEOUT → timeout），把网络故障误报成任务超时。
                     "error_chain": _cause_chain(d) or None,
                     "error_message": msg},
                text=msg))


def _on_tool_requested(rec: dict, d: dict, c: _Ctx) -> None:
    tcid = str(rec.get("tool_call_id") or "")
    name = str(d.get("tool_name") or "unknown")
    args = d.get("args")
    in_text = safe_text(args, 400) if args is not None else ""
    c.counts["tool_calls"] += 1
    c.tool_names.append(name)
    slot = c.pending.setdefault(tcid, {})
    slot.update({"name": name, "kind": tool_kind(name), "ts": norm_ts(rec.get("ts")),
                 "input_head": head(in_text, 160),
                 "input_digest": digest(in_text) if in_text else "",
                 "input_bytes": len(in_text.encode("utf-8", "replace")) if in_text else None})
    c.events.append(_base(rec, "tool_call", role="tool", text=head(in_text, 200),
                tool={"id": tcid[:64], "name": name, "kind": tool_kind(name),
                      "input_digest": slot["input_digest"], "input_head": slot["input_head"],
                      "input_bytes": slot["input_bytes"], "output_digest": "",
                      "exit_code": None, "duration_ms": None, "is_mcp": 0}))


def _on_shell_started(rec: dict, d: dict, c: _Ctx) -> None:
    tcid = str(rec.get("tool_call_id") or "")
    slot = c.pending.setdefault(tcid, {})
    cmd = safe_text(d.get("command"), 400)
    slot["cwd"] = safe_text(d.get("cwd"), 200)
    slot["shell_type"] = str(d.get("shell_type") or "")
    if cmd:
        slot["input_head"] = head(cmd, 160)
        slot["input_digest"] = digest(cmd)
    c.events.append(_base(rec, "lifecycle", role="tool", text=head(cmd, 200)))


def _on_shell_finished(rec: dict, d: dict, c: _Ctx) -> None:
    tcid = str(rec.get("tool_call_id") or "")
    slot = c.pending.setdefault(tcid, {})
    slot["exit_code"] = _int(d.get("exit_code"))
    slot["aborted"] = _int(d.get("aborted"))
    slot["output_chars"] = _int(d.get("output_length"))
    c.events.append(_base(rec, "lifecycle", role="tool",
                text=f"exit={slot.get('exit_code')} aborted={slot.get('aborted')}"))


def _on_tool_finished(rec: dict, d: dict, c: _Ctx) -> None:
    tcid = str(rec.get("tool_call_id") or "")
    slot = c.pending.pop(tcid, {})
    name = str(d.get("tool_name") or slot.get("name") or "unknown")
    status = str(d.get("status") or "")
    is_err = bool(d.get("is_error")) or status in ("error", "denied")
    if is_err:
        c.counts["tool_errors"] += 1
        c.counts["errors"] += 1
    out_chars = _int(d.get("text_chars")) or slot.get("output_chars")
    # exit_code 正常由 tool.shell.finished 带进来；非 shell 工具或那条事件缺失时，
    # 退回本事件自带的值，别把已知的退出码丢掉。
    exit_code = slot.get("exit_code")
    if exit_code is None:
        exit_code = _int(d.get("exit_code"))
    started = slot.get("ts") or norm_ts(rec.get("ts"))
    ended = norm_ts(rec.get("ts"))
    # 源里不落工具耗时，用 requested→finished 的时间差补（同一 tool_call_id 才可比）
    dur = None
    if started and ended and ended >= started:
        a, b = parse_ts(started), parse_ts(ended)
        if b >= a > 0:
            dur = int((b - a) * 1000)
    err_text = ""
    if status == "denied":
        err_text = "tool_denied: 权限拒绝"
    extra = {"status": status, "aborted": slot.get("aborted"),
             "output_chars": out_chars, "cwd": slot.get("cwd"),
             "shell_type": slot.get("shell_type"),
             "exit_code": exit_code, "finished_at": ended,
             "permission_source": None, "allowed": None, "human_wait_ms": None,
             "is_mcp": int(name.startswith("mcp") or "mcp" in name.lower())}
    c.events.append(_base(rec, "tool_result", role="tool", is_error=is_err, error_text=err_text,
                duration_ms=dur, text=head(status, 60),
                tool={"id": tcid[:64], "name": name,
                      "kind": slot.get("kind") or tool_kind(name),
                      "input_digest": slot.get("input_digest", ""),
                      "input_head": slot.get("input_head", ""),
                      "input_bytes": slot.get("input_bytes"),
                      "output_digest": "", "exit_code": exit_code,
                      "duration_ms": dur, **extra}))


def _on_permission_requested(rec: dict, d: dict, c: _Ctx) -> None:
    c.counts["permissions"] += 1
    tcid = str(rec.get("tool_call_id") or "")
    ask = safe_text(d.get("ask_message"), 300)
    c.pending.setdefault(tcid, {})["ask"] = ask
    c.events.append(_base(rec, "permission", role="meta", text=ask,
                perm={"ask": ask, "tool_name": str(d.get("tool_name") or ""),
                      "allowed": None, "source": "", "behavior": "requested",
                      "wait_ms": None}))


def _on_permission_resolved(rec: dict, d: dict, c: _Ctx) -> None:
    tcid = str(rec.get("tool_call_id") or "")
    slot = c.pending.setdefault(tcid, {})
    source = str(d.get("source") or "")
    allowed = bool(d.get("allowed"))
    wait = _int(d.get("duration_ms")) or 0
    behavior = str(d.get("decision_behavior") or "")
    if source == "user":
        c.counts["human_permissions"] += 1
        c.human_wait_ms = max(c.human_wait_ms, float(wait))
    slot["permission_source"] = source
    slot["allowed"] = int(allowed)
    slot["human_wait_ms"] = float(wait)
    # 未放行的权限判定是「等待人工确认/被拒」的直接证据，记为错误级事件
    is_err = not allowed and behavior != "allow_policy"
    if is_err:
        c.counts["errors"] += 1
    c.events.append(_base(rec, "permission", role="meta", is_error=is_err,
                error_text="" if allowed else f"permission_{behavior}",
                text=f"{behavior} source={source} wait={wait}ms",
                perm={"ask": slot.get("ask", ""), "tool_name": slot.get("name", ""),
                      "allowed": int(allowed), "source": source, "behavior": behavior,
                      "wait_ms": wait}))


def _on_compression(rec: dict, d: dict, c: _Ctx) -> None:
    before = _int(d.get("tokens_before_compact")) or 0
    c.tokens_before_compact = max(c.tokens_before_compact, before)
    if d.get("stage") == "done":
        c.counts["compressions"] += 1
    failed = "(摘要失败" in str(d.get("summary") or "")
    c.events.append(_base(rec, "compression", role="meta", is_error=failed,
                error_text="compression_failed" if failed else "",
                req={"stage": str(d.get("stage") or ""), "trigger": str(d.get("trigger") or ""),
                     "tokens_before": before},
                text=f"stage={d.get('stage')} trigger={d.get('trigger')} before={before}"))


def _on_turn_finished(rec: dict, d: dict, c: _Ctx) -> None:
    reason = str(d.get("reason") or "")
    c.turn_reasons.append(reason)
    err = safe_text(d.get("error"), 300)
    ans = safe_text(d.get("answer"), 400)
    if ans:
        c.last_answer = ans
    # oagent.events.v1 在 turn.finished 里显式写九态终态与归因（status/error_type），
    # 还带本回合独立计数。显式值优先于任何文本推断，派生层直接取用。
    explicit_status = str(d.get("status") or "")
    explicit_err = d.get("error_type")
    if explicit_status:
        c.turn_statuses.append(explicit_status)
    is_err = (explicit_status in ("failed", "timeout", "quota_limited", "denied",
                                 "interrupted")
              or reason != "end_turn" or bool(err))
    if is_err:
        c.counts["errors"] += 1
    c.events.append(_base(rec, "lifecycle", is_error=is_err, error_text=err,
                duration_ms=_ms(d.get("duration_ms")),
                model=str(d.get("model") or ""),
                finish_reason=reason or explicit_status,
                req={"reason": reason, "num_turns": _int(d.get("num_turns")),
                     "answer": head(ans, 200),
                     "status": explicit_status,
                     "error_type": (str(explicit_err) if explicit_err else ""),
                     "task_type": str(d.get("task_type") or ""),
                     "prompt_profile": str(d.get("prompt_profile") or ""),
                     "steps": _int(d.get("steps")),
                     "in_tok": _int(d.get("in_tok")), "out_tok": _int(d.get("out_tok")),
                     "model_req": _int(d.get("model_req")),
                     "model_fail": _int(d.get("model_fail")),
                     "tool_calls": _int(d.get("tool_calls")),
                     "tool_err": _int(d.get("tool_err")),
                     "human_wait_ms": _int(d.get("human_wait_ms"))},
                text=f"reason={reason or explicit_status} steps={d.get('num_turns')}"))


def _on_run_started(rec: dict, d: dict, c: _Ctx) -> None:
    c.run_data.update({
        "run_id": str(d.get("run_id") or c.run_id),
        "status": str(d.get("status") or "running"),
        "pid": _int(d.get("pid")),
        "alive": 1,
        "started_at": norm_ts(rec.get("ts")),
        "last_heartbeat_at": norm_ts(rec.get("ts")),
    })
    c.events.append(_base(rec, "lifecycle", text="run.started"))


def _on_run_heartbeat(rec: dict, d: dict, c: _Ctx) -> None:
    ts = norm_ts(rec.get("ts"))
    c.run_data.setdefault("run_id", c.run_id)
    c.run_data["last_heartbeat_at"] = ts
    if d.get("pid") is not None:
        c.run_data["pid"] = _int(d.get("pid"))
    c.run_data["alive"] = 1


def _on_run_finished(rec: dict, d: dict, c: _Ctx) -> None:
    c.run_data.setdefault("run_id", c.run_id)
    c.run_data["status"] = str(d.get("status") or "completed")
    c.run_data["alive"] = _int(d.get("alive")) or 0
    c.run_data["ended_at"] = norm_ts(rec.get("ts"))
    if d.get("exit_code") is not None:
        c.run_data["exit_code"] = _int(d.get("exit_code"))
    if d.get("pid") is not None:
        c.run_data["pid"] = _int(d.get("pid"))
    c.events.append(_base(rec, "lifecycle", text="run.finished"))


_HANDLERS: dict[str, Callable[[dict, dict, _Ctx], None]] = {
    "session.config.loaded": _on_session_config,
    "session.phase.finished": _on_session_phase,
    "turn.started": _on_turn_started,
    "input.prompt.submitted": _on_prompt,
    "loop.iteration.started": _on_loop_started,
    "loop.iteration.finished": _on_loop_finished,
    "model.request.started": _on_model_request,
    "model.response.completed": _on_model_response,
    "model.request.attempt_failed": _on_model_attempt_failed,
    "tool.requested": _on_tool_requested,
    "tool.shell.started": _on_shell_started,
    "tool.shell.finished": _on_shell_finished,
    "tool.execution.finished": _on_tool_finished,
    "permission.requested": _on_permission_requested,
    "permission.resolved": _on_permission_resolved,
    "compression.progress": _on_compression,
    "turn.finished": _on_turn_finished,
    "run.started": _on_run_started,
    "run.heartbeat": _on_run_heartbeat,
    "run.finished": _on_run_finished,
}


def _session_status(c: _Ctx) -> str:
    """会话终态：优先取 turn.finished 显式声明的九态终态（最严重者优先），
    没有显式值时退回旧的原因/文本推断（配额 > 失败 > 中断 > 成功 > 运行中）。"""
    explicit = set(c.turn_statuses)
    if explicit & {"failed", "denied", "timeout", "quota_limited"}:
        for pref in ("quota_limited", "timeout", "denied", "failed"):
            if pref in explicit:
                return pref
    if "interrupted" in explicit:
        return "interrupted"
    if "success" in explicit and not (explicit - {"success"}):
        return "success"
    reasons = set(c.turn_reasons)
    texts = " ".join(e.error_text for e in c.events if e.error_text).lower()
    if "429" in texts or "quota" in texts or "usage limit" in texts:
        return "quota_limited"
    if "error" in reasons:
        return "failed"
    if "abort" in reasons:
        return "interrupted"
    if "end_turn" in reasons:
        return "success"
    if explicit:
        return sorted(explicit)[0]
    return "running" if c.events else "unknown"


def _completeness(c: _Ctx) -> str:
    """数据完备度：让看板明确知道这份会话能支撑哪些结论。"""
    if not c.counts["turns"]:
        return "no_turns"
    if c.counts["api_calls"] == 0:
        return "no_model_events"
    return "full"


def parse(path: str | Path, cli: str = "oagent") -> list[SessionDoc]:
    """解析一个 run 的 segments 文件 → 单元素 SessionDoc 列表。"""
    p = Path(path)
    run_id = p.stem
    session_id = p.parent.parent.name if p.parent.name == "segments" else p.parent.name
    project_id = p.parent.parent.parent.name if p.parent.name == "segments" else ""
    c = _Ctx(cli=cli, project=safe_text(project_id, 120), session_id=session_id,
             run_id=run_id, source_ref=f"{cli}:{p}")

    n = 0
    for rec in iter_jsonl(p):
        n += 1
        if n > MAX_EVENTS_PER_RUN:
            break
        handler = _HANDLERS.get(str(rec.get("type") or ""))
        if handler is None:
            # 未知类型也留痕：新事件类型上线时看板不会静默丢数据
            c.events.append(_base(rec, "lifecycle", text=safe_text(rec.get("type"), 80)))
            continue
        try:
            handler(rec, _clean(rec.get("data")), c)
        except Exception:  # noqa: BLE001 - 单条坏事件不该毁掉整个 run
            continue

    stamps = sorted(e.ts for e in c.events if e.ts)
    key = f"{cli}:{session_id}:{run_id}"
    c.counts["data_completeness"] = _completeness(c)
    doc = SessionDoc(
        session_key=key,
        cli=cli,
        source_ref=c.source_ref,
        project=c.project,
        cwd=c.cwd,
        model=c.model,
        # provider 只写事件里真出现的值：拿不到就留空，不猜。
        provider=c.provider,
        started_at=stamps[0] if stamps else "",
        ended_at=stamps[-1] if stamps else "",
        last_event_at=stamps[-1] if stamps else "",
        status=_session_status(c),
        title=head(c.first_prompt, 120),
        counts=dict(c.counts),
        tokens=dict(c.tokens),
        events=c.events,
        session_id=session_id,
        run_id=run_id,
        permission_mode=c.permission_mode,
        cli_version=c.cli_version,
        ctx_len=c.ctx_len,
        is_subagent=c.is_subagent,
        restored=c.restored,
        prompt_summary=head(c.first_prompt, 200),
        output_summary=head(c.last_answer, 200),
        tool_trace=head(",".join(dict.fromkeys(c.tool_names)), 300),
        run_data=dict(c.run_data),
    )
    return [doc]
