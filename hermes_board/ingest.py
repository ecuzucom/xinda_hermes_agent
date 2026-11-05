"""采集编排：sources 发现 → adapters 解析 → derive 派生 → store 落库。

两类源走两条路（见 adapters/__init__.py 的两个契约）：
- **会话型**（PARSERS）→ SessionDoc → derive → tasks/tool_calls/model_calls/events；
- **任务清单型**（TASK_PARSERS）→ 直接产出 tasks 行（origin='plan'），不经 derive，
  因为一张任务卡不是一个会话，硬套 SessionDoc 会让会话列表被规划态污染。

增量口径：以 `SourceFile.fingerprint`（大小+mtime+头4KB）判重，未变化的源跳过。
替换口径：`replace=True` 时，重采某源前先清掉它上一轮的派生行——本库写路径只有
upsert，适配器修正后「少产的任务」不会自己消失，会永远留在失败分母里。
安全口径：全过程对源只读；入库文本一律经过 safe_text（脱敏+抹路径+截断）。
"""
from __future__ import annotations

from typing import Callable

from . import sources
from .adapters import PARSERS, TASK_PARSERS
from .derive import derive
from .store import (already_ingested, fetch_one, init_db, mark_ingested, prune_session,
                    upsert, upsert_event, upsert_model_call, upsert_session, upsert_task,
                    upsert_tool_call)
from .util import now_iso, parse_ts, safe_text

# counts 里的过程计数 → sessions 表的列名（事件流源才填得出）
_COUNT_COLUMNS = (("turns", "n_turns"), ("loops", "n_loops"), ("tool_errors", "n_tool_err"),
                  ("model_fails", "n_model_fail"), ("permissions", "n_permission"),
                  ("human_permissions", "n_human_permission"))


def _session_row(conn, doc, stamp: str) -> dict:
    """SessionDoc → sessions 行：counts/tokens 摊平成列，补齐事件流维度。"""
    row = doc.to_row()
    for key in ("title", "cwd", "project", "prompt_summary", "output_summary",
                "tool_trace"):
        row[key] = safe_text(row.get(key), 300 if key == "tool_trace" else 200)
    counts = row.pop("counts", {}) or {}
    tokens = row.pop("tokens", {}) or {}
    row["message_count"] = counts.get("events", 0)
    row["tool_call_count"] = counts.get("tool_calls", 0)
    row["api_call_count"] = counts.get("api_calls", 0)
    row["input_tokens"] = tokens.get("input", 0)
    row["output_tokens"] = tokens.get("output", 0)
    row["cache_read_tokens"] = tokens.get("cache_read", 0)
    row["reasoning_tokens"] = tokens.get("reasoning", 0)
    row["compression_count"] = counts.get("compressions", 0)
    row["data_completeness"] = counts.get("data_completeness", "")
    for src_key, col in _COUNT_COLUMNS:
        row[col] = counts.get(src_key, 0)
    started, ended = row.get("started_at") or "", row.get("ended_at") or ""
    if started and ended >= started:
        a, b = parse_ts(started), parse_ts(ended)
        row["duration_ms"] = int((b - a) * 1000) if b >= a > 0 else None
    # first_seen_at 是「看板第一次见到这个会话」，重采不得覆盖
    prev = fetch_one(conn, "SELECT first_seen_at FROM sessions WHERE session_key=?",
                     (row["session_key"],))
    row["first_seen_at"] = (prev or {}).get("first_seen_at") or stamp
    row["ingested_at"] = stamp
    row["updated_at"] = stamp
    return row


def _like_prefix(value: str) -> str:
    """转成 LIKE 前缀模式：路径里的 `_`/`%` 是字面量，不是通配符。

    不转义就会让 `a_b.jsonl` 也匹配到 `axb.jsonl`，多清一个会话的行——清理是
    写操作，宁可漏匹配（由新 doc 的 key 兜住）也不能多删。
    """
    esc = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return esc + "%"


def _keys_of_source(conn, sf) -> list[str]:
    """库里当前归属于该源文件的 session_key（按 sessions.source_ref 前缀）。

    sessions 行永不删除，所以「任务还在、会话已不在本轮产出里」的幽灵行也能经
    这一路被找回并清掉；只按新 doc 的 key 清是不行的——适配器换 key 口径时
    （opencode 就是：prompt-history 不再产任务）旧 key 与新一轮的 key 并不相连。

    两种登记姿势都要认：转录适配器写 `路径` 或 `路径#…`，segments 写 `cli:路径`。
    """
    patterns = (_like_prefix(str(sf.path)), _like_prefix(sf.ref))
    q = ("select session_key from sessions where "
         "source_ref like ? escape '\\' or source_ref like ? escape '\\'")
    rows = conn.execute(q, patterns).fetchall()
    return [str(r[0]) for r in rows if r[0]]


def run_ingest(conn, clis: list[str] | None = None, since_days: int = 0,
               force: bool = False, full: bool = False, replace: bool = False,
               log: Callable[[str], None] | None = None) -> dict:
    """执行一轮采集，返回统计摘要。

    force: 忽略增量指纹全量重采；full: 忽略文件数上限（谨慎，可能很慢）。
    replace: 重采某源前先按源清掉它上一轮的派生行（删除写入）。默认关——
        写路径只有 upsert，适配器修正后少产的任务不会自己消失，会继续进失败
        分母；但清行是对库的破坏性动作，必须由调用方点名，不给「顺手重采」留门。
    """
    say = log or (lambda _s: None)
    init_db(conn)
    max_files = 10 ** 9 if full else sources.MAX_FILES
    files = sources.discover(clis=clis, since_days=since_days, max_files=max_files)
    budget = sources.budget_of(files)
    say(f"discover: {budget['files']} files / {budget['mb']} MB "
        f"(oversized={budget['oversized']})")

    stats = {"files": 0, "skipped": 0, "sessions": 0, "tasks": 0, "plan_tasks": 0,
             "tool_calls": 0, "model_calls": 0, "events": 0, "runs": 0, "parse_errors": 0,
             "pruned": 0}
    stamp = now_iso()
    for sf in files:
        if not force and already_ingested(conn, sf.ref, sf.fingerprint):
            stats["skipped"] += 1
            continue

        # 任务清单型源：直接落 tasks，不进 derive
        task_parser = TASK_PARSERS.get(sf.shape)
        if task_parser is not None:
            try:
                rows = task_parser(sf.path, cli=sf.cli)
            except Exception as exc:  # noqa: BLE001 - 单源失败不该中断整轮采集
                stats["parse_errors"] += 1
                say(f"parse_fail: {sf.ref} -> {type(exc).__name__}: {safe_text(exc, 120)}")
                continue
            if replace:
                for key in set(_keys_of_source(conn, sf)) | {
                        str(r.get("session_key") or "") for r in rows if r.get("session_key")}:
                    stats["pruned"] += prune_session(conn, key)
            for trow in rows:
                stats["plan_tasks"] += upsert(conn, "tasks", trow)
            mark_ingested(conn, sf.ref, sf.cli, sf.fingerprint, len(rows))
            stats["files"] += 1
            continue

        parser = PARSERS.get(sf.shape)
        if parser is None:
            stats["parse_errors"] += 1
            continue
        try:
            docs = parser(sf.path, cli=sf.cli)
        except Exception as exc:  # noqa: BLE001 - 单源失败不该中断整轮采集
            stats["parse_errors"] += 1
            say(f"parse_fail: {sf.ref} -> {type(exc).__name__}: {safe_text(exc, 120)}")
            continue
        if replace:
            for key in set(_keys_of_source(conn, sf)) | {d.session_key for d in docs}:
                stats["pruned"] += prune_session(conn, key)
        for doc in docs:
            doc.archived = doc.archived or sf.archived
            upsert_session(conn, _session_row(conn, doc, stamp))
            stats["sessions"] += 1

            derived = derive(doc)
            for t in derived["tasks"]:
                upsert_task(conn, t)
            for tc in derived["tool_calls"]:
                upsert_tool_call(conn, tc)
            for mc in derived["model_calls"]:
                upsert_model_call(conn, mc)
            for ev in derived["events"]:
                upsert_event(conn, ev)
            for run in derived["runs"]:
                stats["runs"] += upsert(conn, "runs", run)
            stats["tasks"] += len(derived["tasks"])
            stats["tool_calls"] += len(derived["tool_calls"])
            stats["model_calls"] += len(derived["model_calls"])
            stats["events"] += len(derived["events"])
        mark_ingested(conn, sf.ref, sf.cli, sf.fingerprint, len(docs))
        stats["files"] += 1
        if stats["files"] % 50 == 0:
            conn.commit()
            say(f"progress: {stats['files']}/{len(files)} files")
    conn.commit()
    say(f"ingest done: {stats}")
    return stats
