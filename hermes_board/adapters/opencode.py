"""OpenCode 适配器：两个源，只有会话库算任务真源。

- `~/.local/share/opencode/opencode.db`（SQLite v2，只读）：`session_v2` 给模型、
  用量、时间与项目路径，`session_message` 给 `user` / `assistant` / `idle` 三类行。
  `idle` 行带 `outcome` 与 `error`，是 OpenCode 自己对「这一轮怎么收场」的判定，
  所以这里的终态是源给的，不是派生层猜的。
- `~/.local/state/opencode/prompt-history.jsonl`：TUI 的输入历史。实测每行只有
  `{input, parts, mode}` 三个键（既没有旧注释里写的 `ts`，也没有 `model`），
  环形缓冲、含 9 条重复的 `go on`——它是「按过什么键」的历史，不是任务日志。
  适配器仍留一个 sessions 行来记「本机用过 OpenCode 且转录已丢」，但不再按行切轮
  建任务：此前每行建一个任务、每个都判成 interrupted，等于把 50 条没有任何终态
  证据的记录塞进失败率分母。

错误归因仍只认全仓唯一真源 `errors`：OpenCode 的错误名（实测自 opencode v2.2.5
内嵌枚举：provider.* / tool.* / permission.* / compaction.*）先经 `_OPENCODE_KIND`
归一成 `ERROR_KINDS` 里的既有名字；不在表里的交给文本规则，规则也判不出就留空，
宁可让看板上出现「归因为空」，也不要靠猜把失败判成成功。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ..errors import classify_error
from ..util import head, iter_jsonl, norm_ts, text_of
from .base import Event, SessionDoc, extract_usage, text_event

# OpenCode 的错误名 → ERROR_KINDS 的既有名字（用例断言取值合法，防词表漂移）。
_OPENCODE_KIND = {
    "provider.auth": "auth_failed",
    "provider.rate-limit": "quota_limited",
    "provider.quota": "quota_limited",
    "provider.free-limit": "quota_limited",
    "provider.chatgpt-limit": "quota_limited",
    "provider.no-route": "model_unavailable",
    "provider.unsupported-operation": "model_unavailable",
    "provider.timeout": "timeout",
    "provider.transport": "transport_error",
    "provider.invalid-request": "bad_response",
    "provider.invalid-output": "output_format_error",
    "provider.content-filter": "security_block",
    "permission.rejected": "permission_denied",
    "tool.execution": "tool_execution_error",
    "tool.input-incomplete": "tool_execution_error",
    "tool.input-json": "tool_execution_error",
    "tool.result-missing": "tool_execution_error",
    "tool.unknown": "tool_execution_error",
    "compaction.failed": "compression_failed",
    "compaction.unavailable": "compression_failed",
}

# 归因名 → 九态终态：与 derive._status_of 的分档同口径（配额、超时、人工拒绝各有
# 自己的终态，其余落 failed），否则会出现「归因 quota_limited、状态 failed」的错位。
_KIND_STATUS = {
    "quota_limited": "quota_limited",
    "timeout": "timeout",
    "permission_denied": "denied",
    "user_denied": "denied",
}

_IDLE_OK = ("ok", "success", "completed", "finished")
_SQLITE_MAGIC = b"SQLite format 3"


def _connect(path: Path) -> sqlite3.Connection | None:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
        conn.execute("PRAGMA query_only=ON")
        return conn
    except sqlite3.Error:
        return None


def _json(val) -> dict:
    if isinstance(val, dict):
        return val
    if not val:
        return {}
    try:
        parsed = json.loads(val)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _model_of(obj, fallback: tuple[str, str] = ("", "")) -> tuple[str, str]:
    """模型字段归一：`{"id": ..., "providerID": ...}`，也容下单个模型名字符串。"""
    if isinstance(obj, str) and obj and not obj.lstrip().startswith("{"):
        return (obj, fallback[1])
    data = _json(obj)
    model = str(data.get("id") or "")
    provider = str(data.get("providerID") or "")
    return (model or fallback[0], provider or fallback[1])


def _error_of(data: dict) -> tuple[str, str, int | None]:
    """(归因名, 错误文本, HTTP 状态码)——错误文本保留源里的原始文案做证据。"""
    err = data.get("error")
    if not isinstance(err, dict):
        return "", "", None
    etype = str(err.get("type") or "")
    message = str(err.get("message") or "")
    text = f"{etype}: {message}" if etype else message
    code = err.get("status")
    kind = _OPENCODE_KIND.get(etype) or ""
    if not kind and text:
        kind = classify_error(text, code)
    return kind, head(text, 300), code if isinstance(code, int) else None


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    try:
        return bool(conn.execute(
            "select 1 from sqlite_master where type='table' and name=?",
            (table,)).fetchone())
    except sqlite3.Error:
        return False


def parse_db(path: Path, **kw) -> list[SessionDoc]:
    conn = _connect(path)
    if conn is None or not _has_table(conn, "session_v2"):
        return []
    try:
        projects: dict[str, str] = {}
        if _has_table(conn, "project"):
            try:
                for pid, worktree in conn.execute("select id, worktree from project"):
                    projects[str(pid)] = str(worktree or "")
            except sqlite3.Error:
                projects = {}
        sessions_sql = (
            "select id, project_id, parent_id, title, slug, model, permission, "
            "cost, tokens_input, tokens_output, tokens_reasoning, tokens_cache_read, "
            "time_created, time_updated, time_idle, idle_outcome, resume_attempts, "
            "version, directory, time_archived from session_v2")
        try:
            sessions = conn.execute(sessions_sql).fetchall()
        except sqlite3.Error:
            return []

        docs: list[SessionDoc] = []
        for row in sessions:
            (sid, project_id, parent_id, title, slug, model_raw, permission,
             cost, tok_in, tok_out, tok_reason, tok_cache, t_created, t_updated,
             t_idle, idle_outcome, resume_attempts, version, directory,
             t_archived) = row
            sess_model, sess_provider = _model_of(model_raw)
            events, err_seen = _message_events(conn, str(sid), sess_model,
                                               sess_provider)
            if not events:
                continue
            stamps = sorted(e.ts for e in events if e.ts)
            first_user = next((e for e in events if e.role == "user"), None)
            cwd = str(directory or projects.get(str(project_id) or "") or "")
            docs.append(SessionDoc(
                session_key=f"opencode:{sid}"[:180],
                cli="opencode",
                source_ref=f"{path}#session/{sid}",
                project=head(cwd, 200),
                cwd=head(cwd, 200),
                model=sess_model,
                provider=sess_provider,
                started_at=norm_ts(t_created) or (stamps[0] if stamps else ""),
                ended_at=norm_ts(t_updated or t_idle) or (stamps[-1] if stamps else ""),
                archived=bool(t_archived),
                title=head(title or slug or (first_user.text if first_user else ""), 200),
                counts={"events": len(events), "errors": len(err_seen),
                        "tool_calls": sum(1 for e in events if e.tool),
                        "api_calls": sum(1 for e in events
                                         if e.kind == "model_request"),
                        "resume_attempts": resume_attempts or 0,
                        "data_completeness": "sessions_v2"},
                tokens={"input": tok_in or 0, "output": tok_out or 0,
                        "cache_read": tok_cache or 0, "reasoning": tok_reason or 0},
                cost_usd=cost if isinstance(cost, float) and cost else None,
                cli_version=str(version or ""),
                permission_mode=str(permission or ""),
                session_id=str(sid),
                is_subagent=bool(parent_id),
                last_event_at=norm_ts(t_idle) or (stamps[-1] if stamps else ""),
                events=events,
            ))
        return docs
    finally:
        conn.close()


def _message_events(conn: sqlite3.Connection, sid: str, sess_model: str,
                    sess_provider: str) -> tuple[list[Event], list[str]]:
    """session_message 行 → 统一事件流；返回 (事件, 该会话出现过的归因)。

    `idle` 是会话级收尾，因此它落成 `turn.finished`：派生层据此判终态，不再靠猜。
    没有 `idle` 行的会话（进程被杀 / 转录不全）不会得到显式终态——若期间出现过
    错误，补一个「终止原因非正常」的 turn.finished，避免带错误的轮被判成成功。
    """
    events: list[Event] = []
    errors_seen: list[str] = []
    idle_seen = False
    pending_error_terminal = False
    try:
        cur = conn.execute(
            "select type, seq, time_created, time_updated, data from session_message "
            "where session_id=? order by seq, rowid", (sid,))
        rows = cur.fetchall()
    except sqlite3.Error:
        return [], []

    for mtype, seq, created, updated, raw in rows:
        data = _json(raw)
        stamp = norm_ts(created or updated)
        kind = str(mtype or "")
        if kind == "user":
            body = str(data.get("text") or "")
            if not body:
                continue
            events.append(text_event(body, "user", ts=stamp))
        elif kind == "assistant":
            err_kind, err_text, code = _error_of(data)
            content = text_of(data.get("content"))
            model, provider = _model_of(data.get("model"), (sess_model, sess_provider))
            usage = data.get("tokens") or data.get("usage")
            inp, out = extract_usage(usage)
            mtime = data.get("time") if isinstance(data.get("time"), dict) else {}
            dur = None
            if isinstance(mtime.get("created"), int) and isinstance(
                    mtime.get("completed"), int):
                dur = max(0, mtime["completed"] - mtime["created"])
            if err_kind:
                errors_seen.append(err_kind)
            elif err_text:
                pending_error_terminal = True
            events.append(Event(
                ts=stamp, role="assistant", kind="model_request",
                text=head(content, 400), model=model, provider=provider,
                input_tokens=inp, output_tokens=out,
                finish_reason=str(data.get("finish") or ""),
                is_error=bool(err_text), error_text=err_text, status_code=code,
                duration_ms=dur, seq=seq if isinstance(seq, int) else None,
            ))
        elif kind == "idle":
            idle_seen = True
            outcome = str(data.get("outcome") or "")
            err_kind, err_text, code = _error_of(data)
            if err_kind:
                errors_seen.append(err_kind)
            req = {"reason": f"idle:{outcome or 'unknown'}"}
            if err_text or err_kind:
                # 源自己说了怎么收场：显式终态 + 归因，派生层不再猜。
                req["status"] = _KIND_STATUS.get(err_kind, "failed")
                if err_kind:
                    req["error_type"] = err_kind
            elif outcome in _IDLE_OK:
                req["reason"] = "end_turn"
                req["status"] = "success"
            # outcome 是别的（或没写）且无错误：不硬造终态，让派生层按内容判。
            events.append(Event(
                ts=stamp, role="meta", kind="lifecycle", type="turn.finished",
                is_error=bool(err_text), error_text=err_text, status_code=code,
                seq=seq if isinstance(seq, int) else None, req=req,
            ))
            pending_error_terminal = False
    if pending_error_terminal and not idle_seen:
        events.append(Event(role="meta", kind="lifecycle", type="turn.finished",
                            req={"reason": "error:unclosed_assistant_error"}))
    return events, errors_seen


def parse_prompts(path: Path, **kw) -> list[SessionDoc]:
    """prompt 历史：留档不建任务（没有终态、没有模型、没有时间戳）。"""
    prompts: list[str] = []
    for row in iter_jsonl(path):
        body = str(row.get("input") or row.get("prompt") or "").strip()
        if body:
            prompts.append(body)
    if not prompts:
        return []
    return [SessionDoc(
        session_key=f"opencode:{path.stem}"[:180],
        cli="opencode",
        source_ref=str(path),
        title=head(prompts[0], 120),
        prompt_summary=head(prompts[-1], 200),
        counts={"events": len(prompts), "prompts": len(prompts),
                "tool_calls": 0, "errors": 0,
                "data_completeness": "prompts_only"},
        # 刻意不给 events：派生层按 user 消息切轮，喂进去就是 50 个假任务。
        events=[],
    )]


def parse(path: Path, **kw) -> list[SessionDoc]:
    """按内容分派：会话库是 SQLite，提示词历史是 JSONL。"""
    try:
        with path.open("rb") as fh:
            magic = fh.read(len(_SQLITE_MAGIC))
    except OSError:
        return []
    if magic == _SQLITE_MAGIC:
        return parse_db(path, **kw)
    return parse_prompts(path, **kw)
