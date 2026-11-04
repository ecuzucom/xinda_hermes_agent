"""任务清单适配器：Qoder-CN 的规划态任务 → tasks 行（origin='plan'）。

源布局：
    ~/.qoder-cn/tasks/<session_id>/<n>.json          一张任务卡
    ~/.qoder-cn/tasks/<session_id>/.task-locks/<n>.lease   领取标记

与事件流适配器（segments）互补：清单给出**排队中 / 依赖关系 / 标题描述**，
segments 给出**实际耗时与终态**。两者都带 `session_id`，看板因此能分别统计
「计划了多少」和「真的跑完多少」，也能看出哪些卡永远停在队列里。

契约与其它适配器不同：这里返回的是可直接 upsert 的 tasks 行，不是 SessionDoc——
一张任务卡不是一个会话，硬塞进 SessionDoc 会让会话列表被规划态污染。

lease 的坑（实测得来，别改）：`.lease` 在任务完成后**不会被删除**，本机会留下
大量「completed + lease 仍在」的文件。所以只有未开工的 pending/blocked 才因 lease
升格为 running；已进入终态的一律以清单字段为准。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..util import digest, head, norm_ts, now_iso, safe_text

# 清单状态 → 八态口径
STATUS_MAP = {
    "pending": "queued",
    "blocked": "queued",
    "in_progress": "running",
    "completed": "success",
    "deleted": "interrupted",
}
# 已经是终态的清单状态：lease 不得再把它们改判成 running
_FINAL_RAW = ("completed", "deleted", "in_progress")


def _json_load(path: Path) -> dict | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _has_lease(task_dir: Path, tid: str) -> bool:
    """只做存在性判定，不读内容：lease 里可能有 pid/主机信息，看板不需要。"""
    try:
        return os.path.lexists(task_dir / ".task-locks" / f"{tid}.lease")
    except OSError:
        return False


def _lease_mtime(task_dir: Path, tid: str) -> float:
    """返回 lease 文件的 mtime；不存在或读不到时返回 0.0。
    lease 写入时间是「什么时候领取了这张卡」，比 biz.begin_at（session 启动时间）
    更适合用来做 running 任务的僵死判定基准。"""
    try:
        return (task_dir / ".task-locks" / f"{tid}.lease").stat().st_mtime
    except OSError:
        return 0.0


def _resolve_status(raw: str, has_lease: bool) -> tuple[str, str]:
    """返回 (八态状态, 判定依据)。依据必须可读，否则看板上的状态无法被质疑。"""
    if raw in _FINAL_RAW:
        return STATUS_MAP[raw], f"plan_status={raw}"
    if has_lease:
        return "running", f"plan_status={raw}+lease"
    return STATUS_MAP.get(raw, "queued"), f"plan_status={raw}"


def parse_tasks(path: str | Path, cli: str = "qoder-cn") -> list[dict]:
    """一张任务卡文件 → 一行 tasks（解析失败返回空列表，不抛）。"""
    p = Path(path)
    data = _json_load(p)
    if data is None:
        return []

    task_dir = p.parent
    session_id = task_dir.name
    tid = str(data.get("id") or p.stem)
    biz = data.get("businessInfo")
    biz = biz if isinstance(biz, dict) else {}
    raw_status = str(data.get("status") or "")
    has_lease = _has_lease(task_dir, tid)
    status, reason = _resolve_status(raw_status, has_lease)

    subject = safe_text(data.get("subject"), 240)
    description = safe_text(data.get("description"), 900)
    blocked_by = data.get("blockedBy") or []
    begin = norm_ts(biz.get("begin_at"))
    try:
        mtime = p.stat().st_mtime
    except OSError:
        mtime = 0.0
    # running 任务的 started_at 用文件时间戳而非 session begin_at：
    # in_progress → 卡片 mtime = 最后一次状态更新时间；
    # pending+lease → lease mtime = agent 领取时间；
    # 两者都比 biz.begin_at（session 启动时刻）更适合做僵死判定基准。
    if status == "running":
        started_at = (norm_ts(_lease_mtime(task_dir, tid)) if has_lease
                      else norm_ts(mtime) or begin)
    else:
        started_at = begin if status != "queued" else None

    session_key = f"{cli}:{session_id}"
    detail = {
        "description": head(description, 900),
        "active_form": head(safe_text(data.get("activeForm"), 160), 160),
        "blocks": data.get("blocks"),
        "blocked_by": blocked_by,
        "goal": head(safe_text(biz.get("name")), 120),
        "stage": biz.get("stage"),
        "model_key": biz.get("model_key"),
        "cli_version": biz.get("version"),
        "run_ref": biz.get("id"),
    }
    row: dict[str, Any] = {
        "task_id": f"{session_key}#task{tid}"[:180],
        "session_key": session_key,
        "session_id": session_id,
        "cli": cli,
        "seq": int(tid) if str(tid).isdigit() else None,
        "origin": "plan",
        "run_id": str(biz.get("id") or "")[:120] or None,
        "turn_id": None,
        "project": None,           # 由 states.py 从 sessions 回填
        "instruction_digest": digest(f"{subject}\n{description}"),
        "instruction_head": head(subject, 160),
        "title": head(subject, 240),
        "status": status,
        "status_reason": reason,
        "source_status": raw_status + ("+lease" if has_lease else ""),
        "model": biz.get("model_key"),
        "provider": None,
        "permission_mode": None,
        "detail": json.dumps(detail, ensure_ascii=False, default=str)[:1600],
        "queued_at": begin or None,
        "started_at": started_at,
        "ended_at": norm_ts(mtime) if status == "success" and mtime else None,
        "duration_ms": None,
        "num_turns": 0,
        "loop_count": 0,
        "tool_count": 0,
        "model_count": 0,
        "error_count": 0,
        "tool_error_count": 0,
        "model_error_count": 0,
        "continuation_count": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "needs_human": 1 if status == "queued" and blocked_by else 0,
        "human_wait_ms": None,
        "error_type": "",
        "error_fingerprint": "",
        "error_detail": None,
        "exit_code": None,
        "is_subagent": 0,
        "archived": 0,
        "tokens_before_compact": 0,
        "outcome_summary": None,
        "updated_at": now_iso(),
    }
    return [row]
