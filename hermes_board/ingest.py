"""采集编排：sources 发现 → adapters 解析 → derive 派生 → store 落库。

增量口径：以 `SourceFile.fingerprint`（大小+mtime+头4KB）判重，未变化的源跳过。
安全口径：全过程对源只读；入库文本一律经过 safe_text（脱敏+抹路径+截断）。
"""
from __future__ import annotations

import time
from typing import Callable

from . import sources
from .adapters import PARSERS
from .derive import derive
from .store import (already_ingested, init_db, mark_ingested, upsert_model_call,
                    upsert_session, upsert_task, upsert_tool_call)
from .util import now_iso, safe_text


def run_ingest(conn, clis: list[str] | None = None, since_days: int = 0,
               force: bool = False, full: bool = False,
               log: Callable[[str], None] | None = None) -> dict:
    """执行一轮采集，返回统计摘要。

    force: 忽略增量指纹全量重采；full: 忽略文件数上限（谨慎，可能很慢）。
    """
    say = log or (lambda _s: None)
    init_db(conn)
    max_files = 10 ** 9 if full else sources.MAX_FILES
    files = sources.discover(clis=clis, since_days=since_days, max_files=max_files)
    budget = sources.budget_of(files)
    say(f"discover: {budget['files']} files / {budget['mb']} MB "
        f"(oversized={budget['oversized']})")

    stats = {"files": 0, "skipped": 0, "sessions": 0, "tasks": 0,
             "tool_calls": 0, "model_calls": 0, "parse_errors": 0}
    for sf in files:
        if not force and already_ingested(conn, sf.ref, sf.fingerprint):
            stats["skipped"] += 1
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
        for doc in docs:
            doc.archived = doc.archived or sf.archived
            row = doc.to_row()
            row["title"] = safe_text(row.get("title"), 200)
            row["cwd"] = safe_text(row.get("cwd"), 200)
            row["project"] = safe_text(row.get("project"), 200)
            counts = row.pop("counts", {}) or {}
            tokens = row.pop("tokens", {}) or {}
            row["message_count"] = counts.get("events", row.get("message_count") or 0)
            row["tool_call_count"] = counts.get("tool_calls", row.get("tool_call_count") or 0)
            row["api_call_count"] = counts.get("api_calls", row.get("api_call_count") or 0)
            row["input_tokens"] = tokens.get("input", row.get("input_tokens") or 0)
            row["output_tokens"] = tokens.get("output", row.get("output_tokens") or 0)
            row["cache_read_tokens"] = tokens.get("cache_read", row.get("cache_read_tokens") or 0)
            row["reasoning_tokens"] = tokens.get("reasoning", row.get("reasoning_tokens") or 0)
            row["compression_count"] = counts.get("compressions", row.get("compression_count") or 0)
            row["data_completeness"] = counts.get("data_completeness", "")
            row["ingested_at"] = now_iso()
            upsert_session(conn, row)
            stats["sessions"] += 1

            derived = derive(doc)
            for t in derived["tasks"]:
                upsert_task(conn, t)
            for tc in derived["tool_calls"]:
                upsert_tool_call(conn, tc)
            for mc in derived["model_calls"]:
                upsert_model_call(conn, mc)
            stats["tasks"] += len(derived["tasks"])
            stats["tool_calls"] += len(derived["tool_calls"])
            stats["model_calls"] += len(derived["model_calls"])
        mark_ingested(conn, sf.ref, sf.cli, sf.fingerprint, len(docs))
        stats["files"] += 1
        if stats["files"] % 50 == 0:
            conn.commit()
            say(f"progress: {stats['files']}/{len(files)} files")
    conn.commit()
    say(f"ingest done: {stats}")
    return stats
