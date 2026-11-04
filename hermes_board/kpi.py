"""指标聚合：任务数/成功率/失败率/耗时分布/当前运行/失败 TopN/模型与 CLI 用量。

全部是纯 SQL（sqlite stdlib），可按 cli/model/project/since/status 筛选。

率的分母只算终态（errors.TERMINAL_STATUSES），与 states.rollup 同口径：把排队中/
运行中/等待人工这些在制品算进分母，成功率会随队列长度漂移。quota_limited、
interrupted 同样是失败，不得掉出失败统计。
"""
from __future__ import annotations

from .errors import TERMINAL_SQL
from .store import fetch_all


def _where(filters: dict) -> tuple[str, list]:
    conds, params = [], []
    if filters.get("cli"):
        conds.append("cli = ?"); params.append(filters["cli"])
    if filters.get("status"):
        conds.append("status = ?"); params.append(filters["status"])
    if filters.get("since"):
        conds.append("started_at >= ?"); params.append(filters["since"])
    if filters.get("project"):
        conds.append("session_key IN (SELECT session_key FROM sessions WHERE project LIKE ?)")
        params.append(f"%{filters['project']}%")
    sql = (" AND " + " AND ".join(conds)) if conds else ""
    return sql, params


def kpi(conn, filters: dict | None = None) -> dict:
    f = filters or {}
    where, params = _where(f)
    row = fetch_all(
        conn,
        f"""SELECT COUNT(*) AS tasks,
               SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS ok,
               SUM(CASE WHEN status IN {TERMINAL_SQL} THEN 1 ELSE 0 END) AS terminal,
               SUM(CASE WHEN status IN {TERMINAL_SQL}
                        AND status <> 'success' THEN 1 ELSE 0 END) AS fail,
               SUM(CASE WHEN status IN ('running','queued','awaiting_human') THEN 1 ELSE 0 END) AS active,
               AVG(duration_ms) AS avg_ms, MAX(duration_ms) AS max_ms
        FROM tasks WHERE 1=1{where}""", params)[0]
    terminal = row["terminal"] or 0
    out = {
        "tasks": row["tasks"] or 0,
        "success": row["ok"] or 0,
        "failed": row["fail"] or 0,
        "active": row["active"] or 0,
        "terminal": terminal,
        "success_rate": round((row["ok"] or 0) / terminal, 4) if terminal else None,
        "failure_rate": round((row["fail"] or 0) / terminal, 4) if terminal else None,
        "avg_duration_ms": int(row["avg_ms"]) if row["avg_ms"] else None,
        "max_duration_ms": row["max_ms"],
    }
    # 状态分布
    out["status_breakdown"] = {
        r["status"]: r["n"] for r in fetch_all(
            conn, f"SELECT status, COUNT(*) n FROM tasks WHERE 1=1{where} GROUP BY status",
            params)}
    # 失败 TopN（按 error_type）
    out["failure_top"] = fetch_all(
        conn, f"""SELECT error_type, COUNT(*) n FROM tasks
        WHERE status IN {TERMINAL_SQL} AND status <> 'success'
        AND error_type != ''{where}
        GROUP BY error_type ORDER BY n DESC LIMIT 10""", params)
    # 模型调用次数（本地/云端分列）
    out["model_usage"] = fetch_all(
        conn, f"""SELECT mc.model, mc.endpoint_kind, COUNT(*) n,
                 SUM(mc.input_tokens) in_tok, SUM(mc.output_tokens) out_tok,
                 SUM(CASE WHEN mc.error_type != '' THEN 1 ELSE 0 END) errs
                 FROM model_calls mc JOIN tasks t ON t.task_id = mc.task_id
                 WHERE 1=1{where.replace('cli = ?', 'mc.cli = ?').replace('status = ?', 't.status = ?').replace('started_at >= ?', 'mc.ts >= ?')}
                 GROUP BY mc.model, mc.endpoint_kind ORDER BY n DESC LIMIT 30""", params)
    # CLI 使用次数
    out["cli_usage"] = fetch_all(
        conn, f"SELECT cli, COUNT(*) n FROM tasks WHERE 1=1{where} GROUP BY cli ORDER BY n DESC",
        params)
    # 工具画像：高频 / 高失败 / 异常耗时
    out["tool_top"] = fetch_all(
        conn, f"""SELECT tool_name, tool_kind, COUNT(*) n,
                 SUM(is_error) errs, AVG(duration_ms) avg_ms
                 FROM tool_calls WHERE 1=1{where} GROUP BY tool_name ORDER BY n DESC LIMIT 15""",
        params)
    out["tool_fail_rate"] = fetch_all(
        conn, f"""SELECT tool_name, COUNT(*) n, SUM(is_error) errs,
                 ROUND(1.0*SUM(is_error)/COUNT(*), 3) fail_rate
                 FROM tool_calls WHERE 1=1{where}
                 GROUP BY tool_name HAVING n >= 5 ORDER BY fail_rate DESC LIMIT 10""", params)
    return out


def daily_trend(conn, days: int = 14) -> list[dict]:
    return fetch_all(
        conn, f"""SELECT substr(started_at,1,10) d,
                 COUNT(*) tasks,
                 SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) ok,
                 SUM(CASE WHEN status IN {TERMINAL_SQL}
                          AND status <> 'success' THEN 1 ELSE 0 END) fail
                 FROM tasks WHERE started_at >= date('now', ?) AND length(started_at) >= 10
                 GROUP BY d ORDER BY d""", (f"-{days} days",))
