"""Hermes Agent 适配器：`~/.hermes/**/state.db`（SQLite，只读打开）。

实测表结构（本机 2026-11）：
- `sessions`：model / started_at / ended_at / end_reason / message_count /
  tool_call_count / api_call_count / input_tokens / output_tokens /
  cache_read_tokens / cache_write_tokens / reasoning_tokens / estimated_cost_usd /
  cwd / git_branch / title / profile_name / archived
- `messages`：session_id / role / content / tool_name / tool_calls / timestamp /
  token_count / finish_reason / _compressed_summary
- `session_model_usage`：session_id / model / api_call_count / 各类 token / 成本

只读保证：URI `file:...?mode=ro` + `PRAGMA query_only=ON`，拿不到只读句柄就跳过。
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ..util import head, norm_ts, text_of
from .base import Event, SessionDoc, text_event, tool_event

_SESSION_COLS = ("id, model, started_at, ended_at, end_reason, message_count, "
                 "tool_call_count, api_call_count, input_tokens, output_tokens, "
                 "cache_read_tokens, cache_write_tokens, reasoning_tokens, "
                 "estimated_cost_usd, cwd, git_branch, title, profile_name, archived")


def _connect(path: Path) -> sqlite3.Connection | None:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
        conn.execute("PRAGMA query_only=ON")
        return conn
    except sqlite3.Error:
        return None


def _has_table(conn: sqlite3.Connection, table: str) -> bool:
    try:
        row = conn.execute("select 1 from sqlite_master where type='table' and name=?",
                           (table,)).fetchone()
        return bool(row)
    except sqlite3.Error:
        return False


def _tool_calls_of(raw) -> list[dict]:
    """messages.tool_calls 是 JSON 串，形态各家不一，容错解析。"""
    if not raw:
        return []
    data = raw
    if isinstance(raw, (bytes, bytearray)):
        try:
            data = raw.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - 解码失败按无工具处理
            return []
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except (json.JSONDecodeError, ValueError):
            return []
    if isinstance(data, dict):
        data = data.get("calls") or data.get("tool_calls") or [data]
    if not isinstance(data, list):
        return []
    return [c for c in data if isinstance(c, dict)]


def _call_name(call: dict) -> str:
    """工具名。Responses-API 形态把名字嵌在 `function.name` 里，只取顶层键会得到
    一片 `unknown`（实测本机 hermes state.db 2243/2243 个调用元素都是嵌套形态）。"""
    fn = call.get("function")
    if isinstance(fn, dict) and fn.get("name"):
        return str(fn["name"])
    return str(call.get("name") or call.get("tool_name") or "unknown")


def _call_inputs(call: dict):
    fn = call.get("function")
    if isinstance(fn, dict) and fn.get("arguments") is not None:
        return fn["arguments"]
    return call.get("arguments") or call.get("input") or call.get("params")


def parse(path: Path, **kw) -> list[SessionDoc]:
    conn = _connect(path)
    if conn is None:
        return []
    try:
        if not _has_table(conn, "sessions"):
            return []
        rows = conn.execute(f"select {_SESSION_COLS} from sessions").fetchall()
        usage_by_session: dict[str, list[dict]] = {}
        if _has_table(conn, "session_model_usage"):
            try:
                for row in conn.execute(
                        "select session_id, model, api_call_count, input_tokens, "
                        "output_tokens, estimated_cost_usd from session_model_usage"):
                    usage_by_session.setdefault(str(row[0]), []).append({
                        "model": row[1] or "", "api_call_count": row[2] or 0,
                        "input_tokens": row[3] or 0, "output_tokens": row[4] or 0,
                        "cost_usd": row[5]})
            except sqlite3.Error:
                usage_by_session = {}

        docs: list[SessionDoc] = []
        for row in rows:
            (sid, model, started_at, ended_at, end_reason, msg_count, tool_count,
             api_count, in_tok, out_tok, cache_read, cache_write, reasoning,
             cost, cwd, branch, title, profile, archived) = row
            events: list[Event] = []
            if _has_table(conn, "messages"):
                try:
                    cur = conn.execute(
                        "select session_id, role, content, tool_name, tool_calls, "
                        "timestamp, token_count, finish_reason, _compressed_summary "
                        "from messages where session_id=? order by rowid", (sid,))
                    for m in cur:
                        events.extend(_events_from_message(m))
                except sqlite3.Error:
                    events = []
            usage = usage_by_session.get(str(sid), [])
            docs.append(SessionDoc(
                session_key=f"hermes:{sid}",
                cli="hermes",
                source_ref=f"{path}#sessions/{sid}",
                project=head(cwd or "", 200),
                cwd=head(cwd or "", 200),
                branch=branch or "",
                model=model or (usage[0]["model"] if usage else ""),
                started_at=norm_ts(started_at),
                ended_at=norm_ts(ended_at),
                status=end_reason or "",
                archived=bool(archived),
                title=head(title or "", 200),
                counts={"messages": msg_count or 0, "tool_calls": tool_count or 0,
                        "api_calls": api_count or 0,
                        "model_usage": usage},
                tokens={"input": in_tok or 0, "output": out_tok or 0,
                        "cache_read": cache_read or 0, "cache_write": cache_write or 0,
                        "reasoning": reasoning or 0},
                cost_usd=cost,
                events=events,
            ))
        return docs
    finally:
        conn.close()


def _events_from_message(m) -> list[Event]:
    (_sid, role, content, tool_name, tool_calls, ts, token_count,
     finish_reason, compressed) = m
    out: list[Event] = []
    stamp = norm_ts(ts)
    if compressed:
        out.append(Event(ts=stamp, role="meta", kind="message",
                         text="context_compression", model="", provider=""))
    if role == "user":
        out.append(text_event(text_of(content), "user", ts=ts))
    elif role == "assistant":
        out.append(text_event(text_of(content), "assistant", ts=ts,
                              usage={"output_tokens": token_count} if token_count else None,
                              finish_reason=finish_reason or ""))
    for call in _tool_calls_of(tool_calls):
        name = _call_name(call)
        args = _call_inputs(call)
        out.append(tool_event(name, call_id=str(call.get("id") or call.get("call_id") or ""),
                              inputs=args, ts=stamp))
    if role == "tool" and tool_name:
        out.append(tool_event(str(tool_name), outputs=text_of(content),
                              is_error=(finish_reason == "error"), ts=stamp))
    return out