"""Hermes 看板（统筹卡分派与执行进度）的只读观察层。

读的是 hermes kanban 自己的库与状态机（todo/ready/running/blocked/done/archived），
**不并入** errors.TERMINAL_SQL 与 kpi 的九态口径：那是会话转录派生出来的另一套尺子，
把两套混在一张表里，失败率分母会随看板排队长度漂移（FC-23 同条约束）。

分派关系有两条通道，本层**优先用结构链、无链才退回时间窗**（2026-11-05 实测
inspect-robot-ws 板 27 张卡后确定的口径）：
- `creator_task_id`（created 事件 payload）+ `task_links` 表：统筹卡**在自己板内建卡**
  时 hermes 会写父卡 id，实测 5 张子卡各带父 id ⇒ 这是硬证据，能用就必须用；
- 本轮由 openclaw 外部派单的 3 张卡（统筹卡本身 + 它派的两张执行卡）该字段为 null、
  `parents` 为空 ⇒ 没有结构化父子链，只能按「统筹卡开跑之后新建的卡」推断。
每张分派卡都带 `attribution`（`creator_task_id` / `time_window`）与 `link_evidence`
实测计数，把「这是链接」和「这是推断」分开说，不含混（HC-21/HC-22 同族：
上一版我据最近 8 条 created 事件全是 null 就写成「全为 null、没有结构链」，
当场复算才看到历史轮次的 5 条非空——全称判断必须覆盖全量）。

一切操作只读：连接一律 `mode=ro`，SQLite 在 ro 下拒一切写；库不存在时不建库、
不落地，如实返回 missing 事实。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

# 看板任务的状态全集取自 hermes 自身，本层只按字面统计，不重新归类
ORCHESTRATOR_ASSIGNEE = "coordinator"
_DEFAULT_STALL_MINUTES = 5


def hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _ts(value: Any) -> int | None:
    """看板时间戳实测为 epoch 秒整数；异常形态（None/字符串/0）一律归 None。"""
    if value is None:
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n or None


def _payload(row: dict) -> dict:
    raw = row.get("payload")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {"raw": str(raw)[:200]}
    return data if isinstance(data, dict) else {"raw": str(data)[:200]}


def discover_boards(home: Path | str | None = None) -> list[dict]:
    """列出各战线的看板库。目录不存在 → 空列表（不建任何文件）。"""
    root = Path(home) if home else hermes_home()
    boards_dir = root / "kanban" / "boards"
    out: list[dict] = []
    if not boards_dir.is_dir():
        return out
    for entry in sorted(boards_dir.iterdir()):
        db = entry / "kanban.db"
        if not db.is_file():
            continue
        name, workdir = entry.name, ""
        meta = entry / "board.json"
        if meta.is_file():
            try:
                doc = json.loads(meta.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                doc = {}
            name = doc.get("name") or entry.name
            workdir = doc.get("default_workdir") or ""
        out.append({"slug": entry.name, "db": db, "name": name, "workdir": workdir})
    return out


def _status_counts(conn: sqlite3.Connection) -> dict:
    return {r["status"]: r["n"] for r in _rows(
        conn, "SELECT status, COUNT(*) n FROM tasks GROUP BY status ORDER BY status")}


def _event_trail(conn: sqlite3.Connection, task_id: str, limit: int = 20) -> dict:
    # 按 created_at 取最近，id 只作同刻的兜底：insert 序≠时间序，
    # 用 insert 序会把「补记的旧事件」当成最新进度报出去。
    rows = _rows(conn, "SELECT kind, payload, created_at FROM task_events "
                       "WHERE task_id=? ORDER BY created_at DESC, id DESC LIMIT ?",
                 (task_id, limit))
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    last = rows[0] if rows else None
    return {"last_event": (last["kind"] if last else ""),
            "last_event_at": (_ts(last["created_at"]) if last else None),
            "event_counts": counts,
            "_trail": rows}


def _block_reason(trail: dict) -> str:
    for ev in trail.get("_trail", []):
        if ev["kind"] in ("blocked", "gave_up", "crashed", "timed_out"):
            data = _payload(ev)
            reason = data.get("reason") or data.get("error") or ""
            if reason:
                return f"{ev['kind']}: {str(reason)[:180]}"
    return ""


def _attempt_starts(conn: sqlite3.Connection) -> dict:
    """task_id → **本次尝试（attempt）**的启动时刻。

    口径与运行时 `enforce_max_runtime` 一致：那边写的是
    `COALESCE(r.started_at, t.started_at)`，注释原话「`tasks.started_at` records the
    FIRST start, so retries must be measured from the active task_runs row」。
    观察面若不按 attempt 算，就会把刚被 kill 重开、其实还在预算内的健康卡报成超预算
    （FC-36：现网实测总龄 6,618s／预算 3,600s，attempt 只有 2,979s）。

    以下三种情形一律返回「读不到这条」，由 `_card` 回退首启时钟——与运行时同形，
    绝不因为读不到就判健康：没有 `current_run_id`、`task_runs` 缺行、
    该表不存在（老库或别的看板库形状；整张快照不许因此变成 error）。
    """
    try:
        rows = _rows(conn,
                     "SELECT t.id AS task_id, r.started_at AS attempt_started_at "
                     "FROM tasks t LEFT JOIN task_runs r ON r.id = t.current_run_id")
    except sqlite3.Error:
        return {}
    out: dict[str, int] = {}
    for r in rows:
        ts = _ts(r.get("attempt_started_at"))
        if ts is not None and r.get("task_id") is not None:
            out[str(r["task_id"])] = ts
    return out


def _card(row: dict, trail: dict, now: int, stall_minutes: int,
          attempt_started: int | None = None) -> dict:
    """把一行 tasks 渲染成观察卡。

    三个「已跑」字段是两张时钟，别混：
    - `attempt_elapsed_seconds`：本次尝试至今，取自 `task_runs`（读不到则回退首启），
      **`overrun` 只认这条**，因为预算就是按 attempt 计的；
    - `total_elapsed_seconds` / `elapsed_seconds`：首次启动至今。`elapsed_seconds`
      是 FC-35 先落地的字段名，语义保持首启时钟不改（改了等于悄悄换掉监听指纹的口径），
      要判断「这张卡总共存在多久」读它，要判断「会不会被 kill」读 attempt。
    """
    started = _ts(row.get("started_at"))
    beat = _ts(row.get("last_heartbeat_at"))
    limit_s = _ts(row.get("max_runtime_seconds"))
    status = row["status"]
    running = status == "running"
    # COALESCE(task_runs.started_at, tasks.started_at) 同形
    active = attempt_started or started
    attempt_elapsed = (now - active) if (active and running) else None
    total_elapsed = (now - started) if (started and running) else None
    beat_age = (now - beat) if (beat and running) else None
    return {
        "id": row["id"],
        "title": (row.get("title") or "")[:120],
        "assignee": row.get("assignee") or "",
        "status": status,
        "created_by": row.get("created_by") or "",
        "created_at": _ts(row.get("created_at")),
        "started_at": started,
        "attempt_started_at": attempt_started,
        "completed_at": _ts(row.get("completed_at")),
        "elapsed_seconds": total_elapsed,
        "total_elapsed_seconds": total_elapsed,
        "attempt_elapsed_seconds": attempt_elapsed,
        # 时钟来源如实交出：读数的人要能分辨「在预算内」是真健康还是回退兜底
        "attempt_clock": ("task_runs" if attempt_started else
                          ("first_start" if started else "missing")),
        "heartbeat_at": beat,
        "heartbeat_age_seconds": beat_age,
        "max_runtime_seconds": limit_s,
        # 停滞判据两条独立：心跳没来 / 本次尝试已跑超自己的预算
        "stalled": bool(beat_age is not None and beat_age > stall_minutes * 60),
        "overrun": bool(attempt_elapsed is not None and limit_s
                        and attempt_elapsed > limit_s),
        # 跑着却两张时钟都读不到 ⇒ 无法判断是否会被 kill，不许显示成健康
        "unmeasured": bool(running and attempt_elapsed is None),
        "consecutive_failures": row.get("consecutive_failures") or 0,
        "block_kind": row.get("block_kind") or "",
        "block_reason": _block_reason(trail) if status == "blocked" else "",
        "run_id": row.get("current_run_id"),
        "has_result": bool(row.get("result")),
        "last_event": trail["last_event"],
        "last_event_at": trail["last_event_at"],
        "event_counts": trail["event_counts"],
    }


def _creator_map(conn: sqlite3.Connection) -> tuple[dict, dict]:
    """子卡 id → 父卡 id（created 事件的 creator_task_id 与 task_links 两条通道并集），
    外加 link_evidence 实测计数——计数本身进输出，好让「用了哪条通道」可被当日复算。"""
    parents: dict[str, str] = {}
    attributed = 0
    for row in _rows(conn, "SELECT task_id, payload FROM task_events WHERE kind='created'"):
        cid = _payload(row).get("creator_task_id")
        if cid:
            attributed += 1
            parents[str(row["task_id"])] = str(cid)
    link_rows = _rows(conn, "SELECT parent_id, child_id FROM task_links")
    for row in link_rows:
        if row.get("parent_id") and row.get("child_id"):
            parents.setdefault(str(row["child_id"]), str(row["parent_id"]))
    return parents, {"task_links": len(link_rows),
                     "created_with_creator_task_id": attributed}


def board_snapshot(board: dict, now: int | None = None,
                   stall_minutes: int = _DEFAULT_STALL_MINUTES,
                   hours: float = 0) -> dict:
    """单张看板的只读快照：状态计数 + 统筹卡 + 其时间窗内的分派 + 执行中/受阻明细。"""
    db = Path(board["db"])
    now = int(now if now is not None else time.time())
    out = {"slug": board["slug"], "name": board["name"], "workdir": board["workdir"],
           "db": str(db), "now": now}
    if not db.is_file():
        out["error"] = "missing_db"
        return out
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        out["status_counts"] = _status_counts(conn)
        attempts = _attempt_starts(conn)
        cutoff = int(now - hours * 3600) if hours > 0 else 0
        cards = []
        for row in _rows(conn, "SELECT * FROM tasks ORDER BY created_at"):
            if cutoff and (_ts(row.get("created_at")) or 0) < cutoff:
                continue
            cards.append(_card(row, _event_trail(conn, row["id"]), now, stall_minutes,
                               attempt_started=attempts.get(str(row["id"]))))
        parents, link_evidence = _creator_map(conn)
        slim_keys = ("id", "title", "assignee", "status", "elapsed_seconds",
                     "attempt_elapsed_seconds", "total_elapsed_seconds",
                     "max_runtime_seconds",
                     "heartbeat_age_seconds", "stalled", "overrun", "block_reason",
                     "last_event")
        coordinators = [c for c in cards if c["assignee"] == ORCHESTRATOR_ASSIGNEE]
        dispatches = []
        for orch in coordinators:
            linked = [c for c in cards if parents.get(c["id"]) == orch["id"]]
            anchor = orch["started_at"] or orch["created_at"]
            window = [c for c in cards
                      if c["id"] != orch["id"] and anchor
                      and (c["created_at"] or 0) >= anchor
                      and parents.get(c["id"]) is None]
            if linked:
                chosen, how = linked, "creator_task_id"
            elif orch["status"] in ("running", "ready", "todo", "blocked"):
                # 没有结构链可依据时才用时间窗，并且把用过的锚点一起交出去
                chosen, how = window, "time_window"
            else:
                continue
            dispatches.append({
                "orchestrator": orch,
                "attribution": how,
                "window_from": anchor if how == "time_window" else None,
                "cards": [{k: c[k] for k in slim_keys} for c in chosen],
            })
        out["cards_total"] = len(cards)
        out["running"] = [c for c in cards if c["status"] == "running"]
        out["blocked"] = [c for c in cards if c["status"] == "blocked"]
        out["queued"] = [c for c in cards if c["status"] in ("ready", "todo")]
        out["terminal_recent"] = [c for c in cards
                                  if c["status"] in ("done", "archived")][-10:]
        out["stalled"] = [c for c in cards
                          if c["stalled"] or c["overrun"] or c["unmeasured"]]
        out["dispatches"] = dispatches
        out["link_evidence"] = link_evidence
    except sqlite3.Error as exc:
        out["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    finally:
        conn.close()
    return out


def snapshot_all(home: Path | str | None = None, now: int | None = None,
                 stall_minutes: int = _DEFAULT_STALL_MINUTES,
                 hours: float = 0, slug: str = "") -> list[dict]:
    boards = discover_boards(home)
    if slug:
        boards = [b for b in boards if b["slug"] == slug]
    return [board_snapshot(b, now=now, stall_minutes=stall_minutes, hours=hours)
            for b in boards]


def _line(c: dict) -> str:
    extra = ""
    if c["status"] == "running":
        parts = []
        # 与预算并排的那个数必须是 attempt 时钟：运行时 enforce_max_runtime 就是拿它
        # 比 limit 的，报总龄会让人以为一张还有余量的卡在超时
        run_s = c.get("attempt_elapsed_seconds")
        if run_s is None:
            run_s = c.get("elapsed_seconds")
        if run_s is not None:
            # 把预算一起写出来：只报「已跑 2013s」看不出还剩多少，监听的人
            # 就没法在超预算被 kill 之前决定要不要扩预算或收手
            limit = c.get("max_runtime_seconds")
            parts.append(f"run={run_s}s" + (f"/{limit}s" if limit else ""))
            total = c.get("total_elapsed_seconds")
            if total is not None and run_s is not None and total > run_s:
                # 总龄另起一栏：重试过的卡「存在多久」和「本次跑了多久」差好几个量级
                parts.append(f"总龄={total}s")
        elif c.get("unmeasured"):
            parts.append("⚠时钟不可读")
        if c["heartbeat_age_seconds"] is not None:
            parts.append(f"心跳={c['heartbeat_age_seconds']}s前")
        if c["stalled"]:
            parts.append("⚠停滞")
        if c["overrun"]:
            parts.append("⚠超预算")
        extra = " ".join(parts)
    elif c["status"] == "blocked" and c["block_reason"]:
        extra = c["block_reason"][:120]
    return f"  {c['id']} {c['status']:<8} {c['assignee']:<11} {c['title'][:60]}" + \
           (f"  [{extra}]" if extra else "")


def render(snapshots: list[dict]) -> str:
    if not snapshots:
        return "KANBAN_NO_BOARDS: 没有可读的看板库（HERMES_HOME 指对了吗）"
    lines: list[str] = []
    for s in snapshots:
        if s.get("error"):
            lines.append(f"[{s['slug']}] 读不到：{s['error']}")
            continue
        lines.append(f"[{s['slug']}] {s['name']} 卡数={s['cards_total']} "
                     f"状态={s['status_counts']}")
        shown: set[str] = set()
        for d in s["dispatches"]:
            o = d["orchestrator"]
            lines.append(f"  统筹卡 {o['id']}（{o['status']}，"
                         f"分派归属={d['attribution']}）→ {len(d['cards'])} 张")
            for c in d["cards"]:
                lines.append(_line(c))
                shown.add(c["id"])
        # 窗外的受阻卡才是「谁在等放行」的完整答案；窗内的已经播报过，不重复刷
        waiting = [c for c in s["blocked"] if c["id"] not in shown]
        if waiting:
            lines.append(f"  受阻待放行：{len(waiting)} 张")
            for c in waiting:
                lines.append(_line(c))
        if s["stalled"]:
            lines.append(f"  ⚠ 需人看：{len(s['stalled'])} 张停滞/超预算")
            for c in s["stalled"]:
                lines.append(_line(c))
    return "\n".join(lines)


def signature(snapshots: list[dict]) -> dict:
    """监听用的变化指纹：只放**绝对量**（状态、事件时刻、失败计数、受阻原因）与
    两条已越限判据。绝不放 elapsed/心跳年龄——那是每次轮询都会动的派生值，
    放进去「什么都没发生」也会被视为有进展，监听就成了刷屏机（实测自查发现）。"""
    sig = {}
    for s in snapshots:
        for key in ("running", "blocked", "queued", "stalled"):
            for c in s.get(key, []):
                sig[f"{s['slug']}:{c['id']}"] = (
                    c["status"], c["last_event_at"], c["heartbeat_at"],
                    c["consecutive_failures"], c["stalled"], c["overrun"],
                    c["block_reason"])
    return sig


def watch(interval: int, emit, should_stop=None) -> None:
    """按 interval 秒轮询快照，只在指纹变化时调 emit（首次必发一次全量）。"""
    prev: dict = {}
    while not (should_stop and should_stop()):
        snaps = snapshot_all()
        sig = signature(snaps)
        if sig != prev:
            emit(render(snaps))
            prev = sig
        time.sleep(max(int(interval), 1))
