"""状态收口层：把派生出的行校准成看板可展示的八态事实。

derive 只看单个会话文件，看不到的东西在这里补：
- **排队态回填**：规划清单（origin='plan'）的卡没有 project，从同 session_id 的
  会话行回填，两张表才能按项目对齐；
- **重复调用识别**：同一任务里 tool_name + input_digest 相同的调用打 repeat_seq /
  repeat_count——「反复用同样的参数敲同一条命令」是最典型的无效功；
- **结果相关性**：标出真正决定了任务结局的那次调用（成功轮的最后一次改动 /
  失败轮里与任务同归因的调用），看板因此能一眼定位到该看哪一行；
- **僵死运行态收口**：状态还是 running、但已长时间没有新事件且进程探针未报存活的
  任务/会话，改判 interrupted——否则「运行中」会永久堆积，看板失真。

本层只读源库、只写自己的库，不触碰任何 CLI 的现场文件。
"""
from __future__ import annotations

import time

from . import errors
from .store import fetch_all, fetch_one
from .util import norm_ts, now_iso

# 超过这个分钟数没有新事件、又探不到存活进程，就认为运行态已经僵死
STALE_AFTER_MIN = 120
# 同一入参重复到第几次算「无效功」（3 次里前两次可能是合理的重试）
REPEAT_WASTE_AT = 3
# 参与结果相关性判定的工具类别：只有改动型调用能决定结局，读取型不算
_OUTCOME_KINDS = ("edit", "shell")


def backfill_projects(conn) -> int:
    """把 plan 任务卡缺的 project 从同 session_id 的会话行回填，返回补齐条数。"""
    rows = fetch_all(
        conn,
        "SELECT t.task_id, (SELECT s.project FROM sessions s "
        "  WHERE s.session_id = t.session_id AND s.project IS NOT NULL "
        "  AND s.project <> '' LIMIT 1) AS project "
        "FROM tasks t WHERE (t.project IS NULL OR t.project = '') "
        "  AND t.session_id IS NOT NULL AND t.session_id <> ''")
    stamp = now_iso()
    n = 0
    for r in rows:
        if not r["project"]:
            continue
        conn.execute("UPDATE tasks SET project=?, updated_at=? WHERE task_id=?",
                     (r["project"], stamp, r["task_id"]))
        n += 1
    return n


def mark_repeats(conn) -> dict:
    """标记重复调用：同任务内 (tool_name, input_digest) 相同即视为同一次动作的重放。

    返回 {"marked": 打标行数, "waste_groups": 达到无效功阈值的组数, "waste_calls": 这些
    组里的调用总数}。input_digest 为空的调用不参与——没有入参指纹就无从判断是否重复。
    """
    rows = fetch_all(
        conn, "SELECT call_id, task_id, tool_name, input_digest FROM tool_calls "
              "WHERE input_digest IS NOT NULL AND input_digest <> '' "
              "ORDER BY task_id, ts, call_id")
    groups: dict[tuple, list[str]] = {}
    for r in rows:
        groups.setdefault((r["task_id"], r["tool_name"], r["input_digest"]),
                          []).append(r["call_id"])

    stamp = now_iso()
    marked = 0
    waste_groups = 0
    waste_calls = 0
    for (_task, _name, _dig), call_ids in groups.items():
        total = len(call_ids)
        if total >= REPEAT_WASTE_AT:
            waste_groups += 1
            waste_calls += total
        for seq, call_id in enumerate(call_ids, 1):
            conn.execute("UPDATE tool_calls SET repeat_seq=?, repeat_count=?, "
                         "repeat_key=?, updated_at=? WHERE call_id=?",
                         (seq, total, f"{_name}:{_dig}"[:160], stamp, call_id))
            marked += 1
    return {"marked": marked, "waste_groups": waste_groups, "waste_calls": waste_calls}


def mark_related(conn) -> int:
    """标出决定任务结局的调用，返回打标行数。

    - 失败/超时/配额受限轮：与任务同 error_type 的调用即元凶；
    - 成功轮：最后一次成功的改动型调用（edit/shell）——读取型调用不决定结局；
    - 其余状态（排队/运行/等待人工/中断）没有可归因的结局，全部清零。
    """
    stamp = now_iso()
    tasks = fetch_all(conn, "SELECT task_id, status, error_type FROM tasks")
    n = 0
    for t in tasks:
        task_id, status, etype = t["task_id"], t["status"], t["error_type"] or ""
        conn.execute("UPDATE tool_calls SET related_to_outcome=0 WHERE task_id=? "
                     "AND related_to_outcome <> 0", (task_id,))
        if status in ("failed", "timeout", "quota_limited") and etype:
            cur = conn.execute(
                "UPDATE tool_calls SET related_to_outcome=1, updated_at=? "
                "WHERE task_id=? AND error_type=?", (stamp, task_id, etype))
            n += cur.rowcount or 0
        elif status == "success":
            hit = fetch_one(
                conn, "SELECT call_id FROM tool_calls WHERE task_id=? AND is_error=0 "
                      "AND tool_kind IN (%s) ORDER BY ts DESC, call_id DESC LIMIT 1"
                      % ",".join("?" for _ in _OUTCOME_KINDS),
                (task_id, *_OUTCOME_KINDS))
            if hit:
                conn.execute("UPDATE tool_calls SET related_to_outcome=1, updated_at=? "
                             "WHERE call_id=?", (stamp, hit["call_id"]))
                n += 1
    return n


def reconcile_stale(conn, stale_minutes: int = STALE_AFTER_MIN) -> dict:
    """把僵死的 running 收口成 interrupted，返回 {"tasks": n, "sessions": m}。

    两道保险，缺一不可：
    1. 最后事件时间早于 cutoff——刚起的任务不该被判死；
       plan 任务走 TASK_PARSERS 不经 derive，ended_at 永远为 None；
       退回 started_at，否则规划清单的僵尸 running 卡永远堆积。
    2. `runs` 表里没有该 run_id 的存活记录——进程探针说还活着就不动它。
    探针表为空时（尚未采集）第 2 条自然放行，只靠时间判定。
    """
    cutoff = norm_ts(time.time() - stale_minutes * 60)
    alive = {r["run_id"] for r in fetch_all(conn, "SELECT run_id FROM runs WHERE alive=1")}
    stamp = now_iso()
    reason = f"超过 {stale_minutes} 分钟无新事件且进程探针未报存活"

    out = {"tasks": 0, "sessions": 0}
    for r in fetch_all(conn, "SELECT task_id, run_id, "
                             "COALESCE(ended_at, started_at) AS last_at "
                             "FROM tasks WHERE status='running'"):
        if r["run_id"] in alive:
            continue
        if not r["last_at"] or r["last_at"] >= cutoff:
            continue
        conn.execute("UPDATE tasks SET status='interrupted', status_reason=?, "
                     "source_status='running', updated_at=? WHERE task_id=?",
                     (reason, stamp, r["task_id"]))
        out["tasks"] += 1
    for r in fetch_all(conn, "SELECT session_key, run_id, COALESCE(last_event_at, "
                             "ended_at) AS last_at FROM sessions WHERE status='running'"):
        if r["run_id"] in alive:
            continue
        if not r["last_at"] or r["last_at"] >= cutoff:
            continue
        conn.execute("UPDATE sessions SET status='interrupted', updated_at=? "
                     "WHERE session_key=?", (stamp, r["session_key"]))
        out["sessions"] += 1
    return out


def rollup(conn) -> dict:
    """八态汇总：总体 / 按 cli / 按项目 / 按来源（plan vs turn）。

    分母口径分开给：`terminal_rate` 只算终态（errors.TERMINAL_STATUSES），排队中/
    运行中/等待人工不计入成功率分母——把在制品算进分母会让成功率随队列长度漂移。
    """
    rows = fetch_all(conn, "SELECT cli, project, origin, status, COUNT(*) AS n "
                           "FROM tasks GROUP BY cli, project, origin, status")
    by_status: dict[str, int] = {s: 0 for s in errors.TASK_STATUSES}
    by_cli: dict[str, dict[str, int]] = {}
    by_project: dict[str, dict[str, int]] = {}
    by_origin: dict[str, dict[str, int]] = {}
    total = 0
    for r in rows:
        n, status = r["n"], r["status"] or "unknown"
        total += n
        by_status[status] = by_status.get(status, 0) + n
        for bucket, key in ((by_cli, r["cli"] or "unknown"),
                            (by_project, r["project"] or "未归属"),
                            (by_origin, r["origin"] or "turn")):
            slot = bucket.setdefault(key, {})
            slot[status] = slot.get(status, 0) + n
    terminal = sum(by_status.get(s, 0) for s in errors.TERMINAL_STATUSES)
    return {
        "total": total,
        "by_status": by_status,
        "by_cli": by_cli,
        "by_project": by_project,
        "by_origin": by_origin,
        "terminal": terminal,
        "terminal_rate": round(by_status.get("success", 0) / terminal, 4) if terminal else None,
        "awaiting_human": by_status.get("awaiting_human", 0),
        "queued": by_status.get("queued", 0),
    }


def repeat_waste(conn, limit: int = 20) -> list[dict]:
    """重复调用浪费点 TopN（工具调用监测的「该修什么」清单）。"""
    return fetch_all(
        conn,
        "SELECT task_id, cli, tool_name, repeat_key, MAX(repeat_count) AS times, "
        "       SUM(is_error) AS errors, MAX(input_head) AS sample "
        "FROM tool_calls WHERE repeat_count >= ? "
        "GROUP BY task_id, tool_name, repeat_key "
        "ORDER BY times DESC, errors DESC LIMIT ?", (REPEAT_WASTE_AT, limit))


def stalled_queue(conn, limit: int = 50) -> list[dict]:
    """长期停在排队中的卡：计划了却从没跑起来的部分（编排断点）。"""
    return fetch_all(
        conn, "SELECT task_id, cli, project, session_id, title, instruction_head, "
              "queued_at, status_reason, detail FROM tasks "
              "WHERE status='queued' ORDER BY COALESCE(queued_at, '') ASC LIMIT ?",
        (limit,))


def recurring_failures(conn, limit: int = 20, min_fails: int = 2) -> list[dict]:
    """同类复发榜：按 instruction_digest 聚合，列出反复带着同一归因失败的工作项。

    README 的核心命题是「同类 bug 反复发生、教训不沉淀」。失败 TopN 按错误类型统计，
    看不出「是不是同一件事在反复踩坑」；这里以工作项（入参指纹）为轴，一个 digest
    带归因地失败 ≥min_fails 次才算复发。只数 `error_type` 非空的失败：没有根因归因的
    终态（多为系统注入的 prompt 或无信号中断）不是「可沉淀的同类 bug」，混进来会把榜
    变成噪声堆。`resolved=1` 表示同一件事最终成功过（已自愈，排到榜尾），
    `resolved=0` 表示至今没做成——这才是真正该沉淀成 lesson 的那一类。
    """
    rows = fetch_all(
        conn,
        f"""SELECT instruction_digest,
                   MAX(instruction_head) AS sample,
                   MAX(cli) AS cli,
                   SUM(CASE WHEN status IN {errors.TERMINAL_SQL}
                            AND status <> 'success'
                            AND error_type <> '' THEN 1 ELSE 0 END) AS fails,
                   SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS oks,
                   GROUP_CONCAT(DISTINCT NULLIF(error_type, '')) AS error_types
            FROM tasks
            WHERE instruction_digest IS NOT NULL AND instruction_digest <> ''
            GROUP BY instruction_digest
            HAVING fails >= ?
            ORDER BY SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) > 0,
                     fails DESC
            LIMIT ?""", (min_fails, limit))
    for r in rows:
        r["resolved"] = 1 if (r["oks"] or 0) > 0 else 0
    return rows


def reconcile(conn, stale_minutes: int = STALE_AFTER_MIN) -> dict:
    """一轮状态收口（采集之后、出报告之前调用）。"""
    stats = {"projects_backfilled": backfill_projects(conn),
             "stale": reconcile_stale(conn, stale_minutes)}
    stats.update({"repeat_" + k: v for k, v in mark_repeats(conn).items()})
    stats["related_marked"] = mark_related(conn)
    stats["rollup"] = rollup(conn)
    conn.commit()
    return stats
