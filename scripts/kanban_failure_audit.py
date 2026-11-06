"""看板失败率审计（只读取数 + 运行时词表对账）。

为什么需要它：2026-11-06 复算四块看板，`task_runs.status` 的取值是
crashed / timed_out / done / completed / blocked / reclaimed / running，
与 `hermes_board.errors.TERMINAL_STATUSES`（success / failed / interrupted /
timeout / quota_limited / denied）**不相交**。后果不是「读数偏低」而是恒为 0/0：
看板侧的失败率、归因、KPI 全在空分母上算，于是「优化失败率」这类判断
只能靠人肉翻库。本模块补一层**词表翻译**，并坚持三条口径：

1. 尺子不动。FC-31 裁定 B（2026-11-05 人类「同意 分母裁定」）明令不改
   `TERMINAL_STATUSES`，所以这里只做映射：`timed_out → timeout`、
   `crashed → failed`、`reclaimed → interrupted`，timeout/interrupted 继续计入失败分母。
2. 没登记过的状态不许静默消失——列进 `unmapped` 并由 CLI 非零退出（失败关闭）。
   分母虚高与虚低都是错，但「悄悄不算」连错都看不见。
3. 只读。`mode=ro` 打开，不留 -wal / -shm（沿用 FC-35 的既有口径）。

映射打通之后，本模块顺带把「降失败率」的四个判据变成每次复算都出的数：
无预算的终态 attempt（没有尺子就谈不上超时）、被杀时心跳是否新鲜（截断还是卡死，
两者修法相反）、重派是否改了参数（同参重派只会再烧一遍预算）、以及各桶墙钟 p50
（成功与失败的分布差才是卡的粒度信号）。少了这几列，失败率只是一个不可归因的标量。

用法：
    python3 scripts/kanban_failure_audit.py                 # 现网四板
    python3 scripts/kanban_failure_audit.py --boards-home DIR
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hermes_board import errors as E  # noqa: E402

UNMAPPED = "unmapped"

# 判「被杀时是否仍在干活」的新鲜度门限。现网 76 条被杀 attempt 的心跳滞后 max=91s
# （2026-11-06 四板复算），120s 能干净地把「在算但没算完」与「卡死」分开——这两类的
# 修法相反（拆卡 vs 加看门狗），所以必须分开计数，不许混在同一个 timeout 里。
HEARTBEAT_FRESH_SECONDS = 120

# 运行时 attempt 层（task_runs.status）→ 九态里的具名桶
RUN_STATUS_MAP = {
    "completed": "success",
    "done": "success",
    "success": "success",
    "crashed": "failed",
    "failed": "failed",
    "timed_out": "timeout",
    "timeout": "timeout",
    "reclaimed": "interrupted",
    "interrupted": "interrupted",
    "quota_limited": "quota_limited",
    "denied": "denied",
    "blocked": "blocked",
    "running": "running",
}

# 任务层（tasks.status）→ 同一套桶；archived/blocked 是「不在分母里但必须可见」的桶
TASK_STATUS_MAP = {
    "todo": "queued",
    "ready": "queued",
    "queued": "queued",
    "running": "running",
    "awaiting_human": "awaiting_human",
    "done": "success",
    "success": "success",
    "completed": "success",
    "archived": "archived",
    "blocked": "blocked",
    "failed": "failed",
    "crashed": "failed",
    "timed_out": "timeout",
    "interrupted": "interrupted",
    "quota_limited": "quota_limited",
    "denied": "denied",
}


def canon_run_status(status) -> str:
    return RUN_STATUS_MAP.get(str(status or "").strip(), UNMAPPED)


def canon_task_status(status) -> str:
    return TASK_STATUS_MAP.get(str(status or "").strip(), UNMAPPED)


def is_terminal_bucket(bucket: str) -> bool:
    """进失败率分母与否的唯一判据：只有九态里的六个终态算。"""
    return bucket in E.TERMINAL_STATUSES


def _ro(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _elapsed_seconds(row: sqlite3.Row) -> int | None:
    try:
        start, end = float(row["started_at"]), float(row["ended_at"])
    except (TypeError, ValueError, KeyError):
        return None
    if end < start:
        return None
    return int(end - start)


def _p50(values: list[int]) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def audit_board(db_path: str) -> dict:
    conn = _ro(db_path)
    buckets: dict[str, int] = {}
    unmapped: list[str] = []
    suspects: list[dict] = []
    spent_by_bucket: dict[str, list[int]] = {}
    seconds_by_bucket: dict[str, int] = {}
    terminal = failed = no_budget = 0
    killed_with_hb = productive_at_kill = hb_gap_max = 0
    # task_id → [(bucket, budget)]，重派链的判据要按卡聚合，所以先攒明细
    attempts: dict[str, list[tuple[str, int | None]]] = {}
    for r in conn.execute("select task_id, status, started_at, ended_at,"
                          " max_runtime_seconds, last_heartbeat_at from task_runs"):
        bucket = canon_run_status(r["status"])
        buckets[bucket] = buckets.get(bucket, 0) + 1
        budget = None if r["max_runtime_seconds"] is None else int(r["max_runtime_seconds"])
        attempts.setdefault(str(r["task_id"]), []).append((bucket, budget))
        if bucket == UNMAPPED:
            if str(r["status"]) not in unmapped:
                unmapped.append(str(r["status"]))
            continue
        spent = _elapsed_seconds(r)
        if spent is not None:
            spent_by_bucket.setdefault(bucket, []).append(spent)
            seconds_by_bucket[bucket] = seconds_by_bucket.get(bucket, 0) + spent
        if is_terminal_bucket(bucket):
            terminal += 1
            if bucket != "success":
                failed += 1
            if budget is None:
                no_budget += 1
        if bucket == "timeout":
            if budget and spent is not None and spent < budget:
                suspects.append({"task_id": r["task_id"],
                                 "attempt_elapsed_seconds": spent,
                                 "max_runtime_seconds": budget})
        if bucket in ("timeout", "failed") and spent is not None:
            try:
                hb, end = float(r["last_heartbeat_at"]), float(r["ended_at"])
            except (TypeError, ValueError, KeyError):
                hb = end = None
            if hb is not None and 0 <= end - hb <= HEARTBEAT_FRESH_SECONDS:
                killed_with_hb += 1
                productive_at_kill += 1
                hb_gap_max = max(hb_gap_max, int(end - hb))
            elif hb is not None and end - hb > HEARTBEAT_FRESH_SECONDS:
                killed_with_hb += 1
                hb_gap_max = max(hb_gap_max, int(end - hb))
    blocked_no_kind: list[str] = []
    for r in conn.execute("select id, status, block_kind from tasks"):
        if canon_task_status(r["status"]) == "blocked" and not str(r["block_kind"] or "").strip():
            blocked_no_kind.append(r["id"])
    retry_without_change = [
        {"task_id": tid, "attempts": len(seq), "max_runtime_seconds": seq[0][1]}
        for tid, seq in sorted(attempts.items())
        if len(seq) >= 2
        and all(b in E.TERMINAL_STATUSES and b != "success" for b, _ in seq)
        and len({b for _, b in seq}) == 1
        and seq[0][1] is not None
    ]
    conn.close()
    return {
        "db": db_path,
        "buckets": buckets,
        "terminal_runs": terminal,
        "failed_runs": failed,
        "failure_rate": (failed / terminal) if terminal else None,
        "unmapped": unmapped,
        "overrun_suspects": suspects,
        "blocked_without_kind": sorted(blocked_no_kind),
        "no_budget_runs": no_budget,
        "killed_with_heartbeat": killed_with_hb,
        "productive_at_kill": productive_at_kill,
        "elapsed_p50_by_bucket": {k: _p50(v) for k, v in sorted(spent_by_bucket.items())},
        "attempt_seconds_by_bucket": dict(sorted(seconds_by_bucket.items())),
        "heartbeat_gap_max_seconds": hb_gap_max,
        "retry_without_change": retry_without_change,
    }


def audit_boards(boards_home: str) -> dict:
    boards: dict[str, dict] = {}
    if os.path.isdir(boards_home):
        for slug in sorted(os.listdir(boards_home)):
            db = os.path.join(boards_home, slug, "kanban.db")
            if os.path.exists(db):
                boards[slug] = audit_board(db)
    totals = {"terminal_runs": 0, "failed_runs": 0, "overrun_suspects": 0,
              "blocked_without_kind": 0, "no_budget_runs": 0,
              "killed_with_heartbeat": 0, "productive_at_kill": 0,
              "retry_without_change": 0, "heartbeat_gap_max_seconds": 0}
    seconds_by_bucket: dict[str, int] = {}
    for rep in boards.values():
        totals["terminal_runs"] += rep["terminal_runs"]
        totals["failed_runs"] += rep["failed_runs"]
        totals["overrun_suspects"] += len(rep["overrun_suspects"])
        totals["blocked_without_kind"] += len(rep["blocked_without_kind"])
        totals["no_budget_runs"] += rep["no_budget_runs"]
        totals["killed_with_heartbeat"] += rep["killed_with_heartbeat"]
        totals["productive_at_kill"] += rep["productive_at_kill"]
        totals["heartbeat_gap_max_seconds"] = max(totals["heartbeat_gap_max_seconds"],
                                                 rep["heartbeat_gap_max_seconds"])
        totals["retry_without_change"] += len(rep["retry_without_change"])
        for k, v in rep["attempt_seconds_by_bucket"].items():
            seconds_by_bucket[k] = seconds_by_bucket.get(k, 0) + v
    t, f = totals["terminal_runs"], totals["failed_runs"]
    totals["failure_rate"] = (f / t) if t else None
    totals["attempt_seconds_by_bucket"] = dict(sorted(seconds_by_bucket.items()))
    totals["success_seconds"] = seconds_by_bucket.get("success", 0)
    # 工时只按终态算：blocked/running 不是「烧掉的算力」，把它们算进失败工时会让
    # 一张等人回执的卡看起来像在消耗 GPU（这正是 51h 那个数要能被反驳的地方）
    totals["failed_seconds"] = sum(v for k, v in seconds_by_bucket.items()
                                   if k in E.TERMINAL_STATUSES and k != "success")
    killed = totals["killed_with_heartbeat"]
    totals["productive_at_kill_share"] = (totals["productive_at_kill"] / killed) if killed else None
    totals["unmapped"] = sorted({s for rep in boards.values() for s in rep["unmapped"]})
    return {"boards_home": boards_home, "boards": boards, "totals": totals}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="看板失败率审计（只读）")
    ap.add_argument("--boards-home",
                    default=os.path.expanduser("~/.hermes/kanban/boards"),
                    help="各战线 kanban.db 的父目录")
    ap.add_argument("--json", action="store_true", help="输出完整 JSON 而非逐板一行")
    args = ap.parse_args(argv)

    out = audit_boards(args.boards_home)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for slug, rep in out["boards"].items():
            rate = "无终态" if rep["failure_rate"] is None else f"{rep['failure_rate'] * 100:.1f}%"
            print(f"[{slug}] 终态 attempt={rep['terminal_runs']} 失败={rep['failed_runs']}"
                  f" 失败率={rate} 桶={rep['buckets']}"
                  f" 疑似误熔断={len(rep['overrun_suspects'])}"
                  f" blocked无原因={len(rep['blocked_without_kind'])}"
                  f" 无预算终态={rep['no_budget_runs']}"
                  f" 被杀时心跳新鲜={rep['productive_at_kill']}/{rep['killed_with_heartbeat']}"
                  f" 重派未改参={len(rep['retry_without_change'])}"
                  f" attempt墙钟p50={rep['elapsed_p50_by_bucket']}")
    tot = out["totals"]
    rate = "无终态" if tot["failure_rate"] is None else f"{tot['failure_rate'] * 100:.1f}%"
    share = "无被杀样本" if tot["productive_at_kill_share"] is None else f"{tot['productive_at_kill_share'] * 100:.0f}%"
    print(f"KANBAN_FAILURE_AUDIT boards={len(out['boards'])}"
          f" terminal={tot['terminal_runs']} failed={tot['failed_runs']} rate={rate}"
          f" overrun_suspects={tot['overrun_suspects']}"
          f" blocked_without_kind={tot['blocked_without_kind']}"
          f" no_budget_terminal={tot['no_budget_runs']}"
          f" productive_at_kill={tot['productive_at_kill']}/{tot['killed_with_heartbeat']}"
          f"({share}, 心跳滞后max={tot['heartbeat_gap_max_seconds']}s)"
          f" retry_without_change={tot['retry_without_change']}"
          f" 工时失败={tot['failed_seconds'] / 3600:.2f}h/成功={tot['success_seconds'] / 3600:.2f}h"
          f" unmapped={len(tot['unmapped'])}")
    if tot["unmapped"]:
        print(f"FAIL 运行时词表未登记: {tot['unmapped']}（新增状态必须先补映射，"
              f"不许悄悄出分母）")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
