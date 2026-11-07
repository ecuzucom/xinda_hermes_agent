#!/usr/bin/env python3
"""任务卡「执行效果」验证：把卡的状态声明和它真实的运行证据摆在一起对。

为什么需要这一步（2026-11-06 实测，inspect-robot-ws 板 36 张卡）：
看板只有 `tasks.status` 一个口径，而 status 是**声明**，不是**结果**。实测
15 张已闭环的卡里，5 张 `archived` 的最后一次 run 是 `timed_out`/`crashed`/
`reclaimed`——按状态看「已归档＝收好了」，按运行结果看是**没跑成**；把这两件
混在一起，效果统计会把失败算成完成。所以本工具按四层各自取证、只在层内说话：

  [1] 状态层  tasks.status / completed_at          —— 卡自己说它到哪一步了
  [2] 运行层  task_runs.outcome / error / summary  —— 最后一次尝试真出了什么
  [3] 交付层  tasks.result / task_attachments / task_comments —— 有没有留下东西
  [4] 预算层  attempt 时钟 vs max_runtime_seconds + 心跳 —— 在不在预算内跑

两张时钟的口径沿用 hermes_board.kanban（FC-36）：预算只跟 `attempt_elapsed_seconds`
比，`total_elapsed_seconds` 不参与判定，也不许在这里另算一套。

只读为本：连接一律 `mode=ro`，SQLite 在 ro 下拒一切写；不联网、不建库、
不落 -wal/-shm；`--text` 也只截断打印 worker 自述文本的长度与前若干字符。
默认不打印 result/summary 正文（那里面是任务结论，可能带内部路径与标识），
只有明确要排错时才开 `--text`。

用法：
    python3 scripts/verify_card_execution.py                 # 全部战线
    python3 scripts/verify_card_execution.py --board inspect-robot-ws
    python3 scripts/verify_card_execution.py --json
    python3 scripts/verify_card_execution.py --text 80       # 打印被标记卡的结论片段
退出码：0 无漂移 · 1 有闭环卡缺运行证据或交付证据 · 2 看板库不存在
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import kanban  # noqa: E402

# 运行层「这次尝试真结束了」的判据不在此处另立：唯一真源是
# kanban.RUN_SUCCESS（FR-V2），下面两处一律运行时取它，不抄字面值。
RUN_FAILED = ("blocked", "crashed", "timed_out", "spawn_failed", "gave_up",
              "reclaimed", "failed")
CLOSED = ("done", "archived")


def _int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _last_runs(conn: sqlite3.Connection) -> dict[str, dict]:
    """task_id → 最后一次 run（按 id 取最大：补记的旧事件不该当最新进度）。"""
    out: dict[str, dict] = {}
    if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_runs'"
    ).fetchone():
        return out
    for r in conn.execute(
            "SELECT task_id, id, status, outcome, started_at, ended_at, "
            "       max_runtime_seconds, error, summary "
            "FROM task_runs ORDER BY id"):
        out[r[0]] = dict(r)
    return out


def _counts(conn: sqlite3.Connection, table: str, col: str = "task_id") -> dict[str, int]:
    if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        return {}
    return {r[0]: r[1] for r in conn.execute(
        f"SELECT {col}, COUNT(*) FROM {table} GROUP BY {col}")}  # noqa: S608 - 常量表名


def _last_events(conn: sqlite3.Connection) -> dict[str, str]:
    """task_id → 最近一个非 heartbeat 事件 kind（心跳每几秒一条，不说明进展）。"""
    out: dict[str, str] = {}
    for r in conn.execute(
            "SELECT task_id, kind FROM task_events "
            "WHERE kind <> 'heartbeat' ORDER BY created_at DESC, id DESC"):
        out.setdefault(r[0], r[1])
    return out


def verify_board(board: dict) -> list[dict]:
    """把一个板渲染成逐卡判定。

    运行中/受阻卡的时钟与停滞判据**取自 kanban 快照**（FC-36 的两张时钟口径只
    在那一处定义，这里不重算）；已闭环卡不需要时钟，快照又只回最近 10 张，
    所以那部分直接读库补齐。
    """
    snap = kanban.board_snapshot(board)
    if snap.get("error"):
        print(f"  [{board['slug']}] 快照读取失败：{snap['error']}", file=sys.stderr)
        return []
    cards = {}
    for key in ("running", "blocked", "queued"):
        for c in snap.get(key) or []:
            cards[c["id"]] = c
    conn = sqlite3.connect(f"file:{board['db']}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    runs = _last_runs(conn)
    attach = _counts(conn, "task_attachments")
    comments = _counts(conn, "task_comments")
    events = _last_events(conn)
    rows = [dict(r) for r in conn.execute("SELECT * FROM tasks ORDER BY created_at")]
    conn.close()

    out: list[dict] = []
    for row in rows:
        tid = row["id"]
        run = runs.get(tid) or {}
        outcome = run.get("outcome")
        status = row["status"]
        result = (row.get("result") or "").strip()
        summary = (run.get("summary") or "").strip()
        card = cards.get(tid, {})
        started, ended = _int(run.get("started_at")), _int(run.get("ended_at"))
        budget = _int(run.get("max_runtime_seconds"))
        attempt_s = (ended - started) if (started and ended) else None

        if status == "done":
            if outcome and outcome != kanban.RUN_SUCCESS:
                verdict, why = "done_outcome_mismatch", (
                    f"卡说 done，最后一次 run 的 outcome 却是 {outcome}")
            elif not outcome:
                verdict, why = "done_no_run", "done 但查不到任何 run 记录"
            elif not (result or summary):
                verdict, why = "done_without_deliverable", (
                    "run completed，但 result 与 run.summary 都是空的")
            else:
                verdict, why = "done_verified", ""
        elif status == "archived":
            if outcome == kanban.RUN_SUCCESS:
                verdict, why = "archived_after_success", ""
            elif outcome in RUN_FAILED:
                verdict, why = "archived_unfinished", (
                    f"归档≠完成：最后一次 run 以 {outcome} 收场")
            elif outcome:
                # 既不算跑完、也不在失败枚举里 ⇒ 上游新增了字面值或本枚举抄漏，
                # 仍是没跑成，但要说成「陌生」才补得回来（并档进 no_run 会吃掉信号）
                verdict, why = "archived_unknown_outcome", (
                    f"最后一次 run 的 outcome={outcome} 不在成功/失败任一枚举里，"
                    "按未跑成处理，需人补枚举或改判据")
            else:
                verdict, why = "archived_no_run", "归档且从未有 run"
        elif status == "running":
            if card.get("unmeasured"):
                verdict, why = "running_unmeasured", "两张时钟都读不到，无法判断是否会被 kill"
            elif card.get("overrun"):
                verdict, why = "running_overrun", "本次尝试已跑超自己的预算"
            elif card.get("stalled"):
                verdict, why = "running_stalled", "心跳超时未更新"
            else:
                verdict, why = "running_healthy", ""
        elif status == "blocked":
            verdict, why = ("blocked_with_reason", "") if card.get("block_reason") \
                else ("blocked_no_reason", "受阻但事件里读不出原因")
        else:
            verdict, why = "not_started", ""

        out.append({
            "board": board["slug"],
            "id": tid,
            "title": (row.get("title") or "")[:120],
            "assignee": row.get("assignee") or "",
            "status": status,
            "verdict": verdict,
            "reason": why,
            "run_id": run.get("id"),
            "run_outcome": outcome,
            "last_event": events.get(tid, ""),
            "run_error": (run.get("error") or "")[:200],
            "last_failure_error": (row.get("last_failure_error") or "")[:200],
            "result_chars": len(result),
            "summary_chars": len(summary),
            "attachments": attach.get(tid, 0),
            "comments": comments.get(tid, 0),
            "consecutive_failures": row.get("consecutive_failures") or 0,
            "completion_contract": row.get("completion_contract") or "",
            "attempt_seconds": attempt_s,
            "budget_seconds": budget,
            # 沿用 kanban 的两张时钟口径，这里只做展示，不重新定义
            "attempt_elapsed_seconds": card.get("attempt_elapsed_seconds"),
            "total_elapsed_seconds": card.get("total_elapsed_seconds"),
            "heartbeat_age_seconds": card.get("heartbeat_age_seconds"),
            "_result_text": result,
            "_summary_text": summary,
        })
    return out


BAD = {
    "done_outcome_mismatch", "done_no_run", "done_without_deliverable",
    "archived_unfinished", "archived_unknown_outcome", "archived_no_run",
    "running_overrun", "running_stalled", "running_unmeasured", "blocked_no_reason",
}


def report(results: list[dict], text_chars: int) -> None:
    if not results:
        print("没有可验证的任务卡（看板库为空或不存在）。")
        return
    boards = sorted({r["board"] for r in results})
    print("任务卡执行效果验证 · 只读（mode=ro，不联网，不写任何库）")
    print(f"战线：{', '.join(boards)}    卡数：{len(results)}")
    closed = [r for r in results if r["status"] in CLOSED]
    print(f"闭环卡：{len(closed)}（done {sum(1 for r in closed if r['status']=='done')}"
          f" / archived {sum(1 for r in closed if r['status']=='archived')}）")

    print("\n逐卡判定")
    for verdict, n in Counter(r["verdict"] for r in results).most_common():
        flag = "✗" if verdict in BAD else "·"
        print(f"  {flag} {verdict:<28} {n}")

    flagged = [r for r in results if r["verdict"] in BAD]
    if flagged:
        print("\n需要复核的卡（状态声明与运行/交付证据不一致）")
        for r in flagged:
            loc = f"{r['board']}/{r['id']}"
            clocks = ""
            if r["attempt_elapsed_seconds"] is not None:
                clocks = (f" attempt={r['attempt_elapsed_seconds']}s"
                          f"/{r['budget_seconds'] or '-'}s")
            print(f"  {loc:<28} {r['status']:<9} {r['verdict']}"
                  f"  run={r['run_outcome'] or '-'}"
                  f" ev={r['last_event'] or '-'}"
                  f" result={r['result_chars']}ch summary={r['summary_chars']}ch"
                  f" attach={r['attachments']}{clocks}")
            if r["reason"]:
                print(f"      ↳ {r['reason']}")
            if text_chars:
                for label, key in (("result", "_result_text"), ("summary", "_summary_text")):
                    body = r[key][:text_chars].replace("\n", " ")
                    if body:
                        print(f"      {label}▸ {body}")
    else:
        print("\n全部闭环卡的运行结果与交付证据一致，无需复核。")

    contracts = Counter(r["completion_contract"] for r in results if r["completion_contract"])
    if contracts:
        print("\n交付约束（completion_contract，来自卡本身，不是本工具的判定）")
        for name, n in contracts.most_common():
            print(f"  {name:<16} {n}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="任务卡执行效果验证（只读）")
    ap.add_argument("--home", help="HERMES_HOME 覆盖（默认取环境变量或 ~/.hermes）")
    ap.add_argument("--board", action="append", default=[], help="只看某个板 slug，可重复")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--text", type=int, default=0, metavar="N",
                    help="对被标记卡打印 result/summary 前 N 个字符（默认不打印正文）")
    args = ap.parse_args(argv)

    home = Path(args.home) if args.home else kanban.hermes_home()
    boards = kanban.discover_boards(home)
    if args.board:
        wanted = set(args.board)
        boards = [b for b in boards if b["slug"] in wanted]
    if not boards:
        print(f"未找到看板库：{home}/kanban/boards/<slug>/kanban.db", file=sys.stderr)
        return 2

    results: list[dict] = []
    for board in boards:
        results.extend(verify_board(board))

    if args.json:
        if not args.text:
            for r in results:
                r.pop("_result_text", None)
                r.pop("_summary_text", None)
        else:
            for r in results:
                r["_result_text"] = r["_result_text"][:args.text]
                r["_summary_text"] = r["_summary_text"][:args.text]
        print(json.dumps(results, ensure_ascii=False, indent=1))
    else:
        report(results, args.text)
    return 1 if any(r["verdict"] in BAD for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
