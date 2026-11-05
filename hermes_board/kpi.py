"""指标聚合：任务数/成功率/失败率/耗时分布/当前运行/失败 TopN/模型与 CLI 用量。

全部是纯 SQL（sqlite stdlib），筛选统一走 filters.task_scope——本层不再自己拼 where，
避免与 report/异常/Web 的口径分叉。任务表一律别名 `t`，调用表 JOIN 时同样以 `t` 引用
任务列，使同一段 scope 片段能安全复用到每个子查询。

率的分母只算终态（errors.TERMINAL_STATUSES），与 states.rollup 同口径：把排队中/
运行中/等待人工这些在制品算进分母，成功率会随队列长度漂移。quota_limited、
interrupted、denied 同样是失败，不得掉出失败统计。
"""
from __future__ import annotations

from .errors import (MISSING_ATTRIBUTION, TERMINAL_SQL, UNATTRIBUTED_WHERE)
from .filters import task_scope
from .store import fetch_all


def kpi(conn, filters: dict | None = None) -> dict:
    where, params = task_scope(filters, alias="t")
    row = fetch_all(
        conn,
        f"""SELECT COUNT(*) AS tasks,
               SUM(CASE WHEN t.status='success' THEN 1 ELSE 0 END) AS ok,
               SUM(CASE WHEN t.status IN {TERMINAL_SQL} THEN 1 ELSE 0 END) AS terminal,
               SUM(CASE WHEN t.status IN {TERMINAL_SQL}
                        AND t.status <> 'success' THEN 1 ELSE 0 END) AS fail,
               SUM(CASE WHEN t.status_reason = ? AND t.status IN {TERMINAL_SQL}
                        AND t.status <> 'success' THEN 1 ELSE 0 END) AS fail_marked,
               SUM(CASE WHEN {UNATTRIBUTED_WHERE} THEN 1 ELSE 0 END) AS fail_unlabelled,
               SUM(CASE WHEN t.status IN ('running','queued','awaiting_human') THEN 1 ELSE 0 END) AS active,
               AVG(t.duration_ms) AS avg_ms, MAX(t.duration_ms) AS max_ms
        FROM tasks t WHERE 1=1{where}""", (MISSING_ATTRIBUTION, *params))[0]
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
        # 裁定 B（FC-31）：failure_rate 的分母不动，但必须同屏给出「这些失败里有几条
        # 说不清依据」，否则 0.389 会被读成一个每条都可核对的数字。
        # marked = 已显式承认的盲区（补它要靠重采/换存储，不靠代填）；
        # unlabelled = 连承认都还没有 = 没跑过状态收口，属 `check-attribution` 的红线。
        "failures_without_basis": {
            "marked": row["fail_marked"] or 0,
            "unlabelled": row["fail_unlabelled"] or 0,
            "basis": MISSING_ATTRIBUTION,
        },
    }
    # 状态分布
    out["status_breakdown"] = {
        r["status"]: r["n"] for r in fetch_all(
            conn, f"SELECT t.status, COUNT(*) n FROM tasks t WHERE 1=1{where} "
                  f"GROUP BY t.status", params)}
    # 失败 TopN（按 error_type）
    out["failure_top"] = fetch_all(
        conn, f"""SELECT t.error_type, COUNT(*) n FROM tasks t
        WHERE t.status IN {TERMINAL_SQL} AND t.status <> 'success'
        AND t.error_type != ''{where}
        GROUP BY t.error_type ORDER BY n DESC LIMIT 10""", params)
    # 模型调用次数（本地/云端分列）：JOIN tasks 后套用同一 scope
    out["model_usage"] = fetch_all(
        conn, f"""SELECT mc.model, mc.endpoint_kind, COUNT(*) n,
                 SUM(mc.input_tokens) in_tok, SUM(mc.output_tokens) out_tok,
                 SUM(CASE WHEN mc.error_type != '' THEN 1 ELSE 0 END) errs
                 FROM model_calls mc JOIN tasks t ON t.task_id = mc.task_id
                 WHERE 1=1{where}
                 GROUP BY mc.model, mc.endpoint_kind ORDER BY n DESC LIMIT 30""", params)
    # CLI 使用次数
    out["cli_usage"] = fetch_all(
        conn, f"SELECT t.cli, COUNT(*) n FROM tasks t WHERE 1=1{where} "
              f"GROUP BY t.cli ORDER BY n DESC", params)
    # 工具画像：高频 / 高失败 / 异常耗时（JOIN tasks 让 scope 生效）
    out["tool_top"] = fetch_all(
        conn, f"""SELECT tc.tool_name, tc.tool_kind, COUNT(*) n,
                 SUM(tc.is_error) errs, AVG(tc.duration_ms) avg_ms
                 FROM tool_calls tc JOIN tasks t ON t.task_id = tc.task_id
                 WHERE 1=1{where} GROUP BY tc.tool_name ORDER BY n DESC LIMIT 15""", params)
    out["tool_fail_rate"] = fetch_all(
        conn, f"""SELECT tc.tool_name, COUNT(*) n, SUM(tc.is_error) errs,
                 ROUND(1.0*SUM(tc.is_error)/COUNT(*), 3) fail_rate
                 FROM tool_calls tc JOIN tasks t ON t.task_id = tc.task_id
                 WHERE 1=1{where}
                 GROUP BY tc.tool_name HAVING n >= 5 ORDER BY fail_rate DESC LIMIT 10""", params)
    return out


def daily_trend(conn, days: int = 14, filters: dict | None = None) -> list[dict]:
    where, params = task_scope(filters, alias="t")
    return fetch_all(
        conn, f"""SELECT substr(t.started_at,1,10) d,
                 COUNT(*) tasks,
                 SUM(CASE WHEN t.status='success' THEN 1 ELSE 0 END) ok,
                 SUM(CASE WHEN t.status IN {TERMINAL_SQL}
                          AND t.status <> 'success' THEN 1 ELSE 0 END) fail
                 FROM tasks t WHERE t.started_at >= date('now', ?)
                 AND length(t.started_at) >= 10{where}
                 GROUP BY d ORDER BY d""", (f"-{days} days", *params))


def failure_trend(conn, days: int = 14, filters: dict | None = None) -> dict:
    """失败趋势数据底座：按天给 tasks/ok/fail，再把失败按 error_type × 天拆开。

    只读聚合、与 `kpi`/`daily_trend` 同一套 `task_scope` 口径——趋势图与总览数字
    必须对得上，否则「趋势显示失败在涨而 KPI 说没涨」又是一处口径分叉。终态失败
    的分母口径与 `daily_trend` 一致（含 quota_limited/denied/interrupted）。
    `by_error_type` 对每类补齐所有出现过的天（缺的那天记 0），方便渲染对齐列。
    """
    where, params = task_scope(filters, alias="t")
    window = f"t.started_at >= date('now', ?) AND length(t.started_at) >= 10{where}"
    series = fetch_all(
        conn, f"""SELECT substr(t.started_at,1,10) d, COUNT(*) tasks,
                 SUM(CASE WHEN t.status='success' THEN 1 ELSE 0 END) ok,
                 SUM(CASE WHEN t.status IN {TERMINAL_SQL}
                          AND t.status <> 'success' THEN 1 ELSE 0 END) fail
                 FROM tasks t WHERE {window}
                 GROUP BY d ORDER BY d""", (f"-{days} days", *params))
    fail_rows = fetch_all(
        conn, f"""SELECT substr(t.started_at,1,10) d,
                 COALESCE(NULLIF(t.error_type, ''), '(未归类)') et, COUNT(*) n
                 FROM tasks t WHERE t.status IN {TERMINAL_SQL} AND t.status <> 'success'
                 AND {window}
                 GROUP BY d, et""", (f"-{days} days", *params))
    day_keys = [r["d"] for r in series]
    by_error: dict[str, dict[str, int]] = {}
    for fr in fail_rows:
        col = by_error.setdefault(fr["et"], {d: 0 for d in day_keys})
        col[fr["d"]] = fr["n"]
    return {"series": series, "days": day_keys, "by_error_type": by_error}
