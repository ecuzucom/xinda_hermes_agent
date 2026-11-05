"""统一任务筛选层：全看板唯一的参数化任务查询入口。

为什么单开一层
    合并前每个统计各自拼 where：kpi 用字符串 `.replace()` 把 `cli = ?` 改写成
    `mc.cli = ?` 塞进 JOIN 查询，project 走子查询，日期只认 started_at……口径随时
    会在某一处漂移（同一条 denied 在任务上算终态失败、在某张图上又被漏掉）。这里把
    「怎么筛任务」写成唯一真源：所有区块（kpi / daily_trend / build_summary / 异常 /
    Web / 报告）都调用 `task_scope`，拿到同一段以 ` AND ` 开头的参数化 SQL 片段。

安全口径
    筛选值一律进 SQL 参数（`?`），绝不拼进 SQL 文本；恶意串（`'; DROP ...`）只会
    作为一个普通取值匹配零行。表别名可配，便于 JOIN 调用表时限定列前缀。

时间口径
    `since` / `until` 用 norm_ts 后的 `YYYY-MM-DDTHH:MM:SS` 文本直接比较（字典序即
    时间序）。`until=YYYY-MM-DD` 含当天——转成次日零点作排他上界，避免「当天有时分
    秒就被 cutoff 掉」。
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

from .store import fetch_all

# 全看板统一的筛选维度（Web 与 CLI 参数与此同名）
FILTER_KEYS = ("cli", "status", "model", "tool", "task_type", "prompt_profile",
               "project", "since", "until")


def _next_day(value: str) -> str:
    """把 `YYYY-MM-DD` 变成次日零点（作排他上界，从而「含当天」）。

    带时分秒的值原样返回（调用方给的就是精确时刻，不再按天取整）。非法日期原样返回，
    交给 SQL 比较自然落空，不在此处抛错拖垮整轮查询。
    """
    s = str(value).strip()
    try:
        d = _dt.date.fromisoformat(s[:10])
    except ValueError:
        return s
    return (_dt.date.fromisoformat(s[:10]) + _dt.timedelta(days=1)).isoformat()


def task_scope(filters: dict | None, alias: str = "t") -> tuple[str, list[Any]]:
    """返回以 ` AND ` 开头的参数化条件片段与并列的参数列表。

    每个维度只在传了非空值时才加条件；空 filters 返回 ("", [])，调用方直接接在
    `WHERE 1=1` 之后即可。`alias` 用于给列名加表前缀（JOIN 调用表时区分 tasks 列）。
    """
    f = filters or {}
    a = f"{alias}." if alias else ""
    conds: list[str] = []
    params: list[Any] = []

    if f.get("cli"):
        conds.append(f"{a}cli = ?")
        params.append(f["cli"])
    if f.get("status"):
        conds.append(f"{a}status = ?")
        params.append(f["status"])
    if f.get("task_type"):
        conds.append(f"{a}task_type = ?")
        params.append(f["task_type"])
    if f.get("prompt_profile"):
        conds.append(f"{a}prompt_profile = ?")
        params.append(f["prompt_profile"])
    # model 既认任务上的模型名，也关联模型调用表：一次任务里换过模型时，调用侧才是全貌
    if f.get("model"):
        conds.append(
            f"({a}model = ? OR EXISTS (SELECT 1 FROM model_calls mc "
            f"WHERE mc.task_id = {a}task_id AND mc.model = ?))")
        params.extend([f["model"], f["model"]])
    # tool 同时匹配 tool_name 与 tool_kind：既能按「Bash」也能按「shell」筛
    if f.get("tool"):
        conds.append(
            f"EXISTS (SELECT 1 FROM tool_calls tc WHERE tc.task_id = {a}task_id "
            f"AND (tc.tool_name = ? OR tc.tool_kind = ?))")
        params.extend([f["tool"], f["tool"]])
    # project：turn 任务自带 project，plan 卡可能缺——兜底回会话行取
    if f.get("project"):
        conds.append(
            f"COALESCE(NULLIF({a}project, ''), (SELECT s.project FROM sessions s "
            f"WHERE s.session_key = {a}session_key)) LIKE ?")
        params.append(f"%{f['project']}%")
    if f.get("since"):
        conds.append(f"{a}started_at >= ?")
        params.append(f["since"])
    if f.get("until"):
        conds.append(f"{a}started_at < ?")
        params.append(_next_day(f["until"]))

    if not conds:
        return "", []
    return " AND " + " AND ".join(conds), params


def task_rows(conn, filters: dict | None = None, limit: int = 100) -> list[dict]:
    """按筛选返回任务行列表（默认最新在前）。所有看板列表页与统计的取数基准。"""
    scope, params = task_scope(filters, alias="t")
    sql = (f"SELECT t.* FROM tasks t WHERE 1=1{scope} "
           f"ORDER BY t.started_at DESC, t.task_id LIMIT ?")
    return fetch_all(conn, sql, (*params, limit))


def clean_filters(raw: dict | None) -> dict:
    """只保留 FILTER_KEYS 里的非空值，供 CLI/Web 把外部参数收敛成规范 filters。"""
    out: dict = {}
    for key in FILTER_KEYS:
        val = (raw or {}).get(key)
        if val not in (None, ""):
            out[key] = val
    return out
