"""报告层：把看板数据导出为 Markdown / JSON / CSV。

报告只引用指纹与短摘要（库里本来就不存原文），输出前再过一次 scrub_paths，
保证开源仓库与分享场景不带本机拓扑。
"""
from __future__ import annotations

import csv
import io
import time
from pathlib import Path

from . import errors, states
from .kpi import daily_trend, failure_trend, kpi
from .issues import analyze as analyze_issues
from .lessons import extract as extract_lessons
from .lessons import strategy_stats
from .store import fetch_all, insert_report
from .util import dumps, now_iso, scrub_paths


def build_summary(conn, filters: dict | None = None) -> dict:
    """一次性拉齐看板核心数据（Web 首页与报告共用）。

    只读：本函数被 Web 每 30s 轮询调用，绝不能写库（server 的只读契约）。
    repeat/related 打标与僵死收口发生在 states.reconcile（由 refresh/analyze 驱动），
    这里只 SELECT 收口后的事实。filters 统一走 filters.task_scope，kpi/trend 与
    任务列表同口径（异常/收口的筛选在 Task 8 接入）。
    """
    return {
        "generated_at": now_iso(),
        "kpi": kpi(conn, filters),
        "trend": daily_trend(conn, filters=filters),
        "failure_trend": failure_trend(conn, filters=filters),
        # states 的三个只读出口：没有它们，八态收口算出的浪费点与排队卡口就停在库里
        "states": {
            "rollup": states.rollup(conn),
            "repeat_waste": states.repeat_waste(conn, limit=10),
            "stalled_queue": states.stalled_queue(conn, limit=10),
            "recurring_failures": states.recurring_failures(conn, limit=10),
        },
        # 策略效果快照（只读）：按 task_type/model/prompt_profile 的终态成功率对比
        "strategy": strategy_stats(conn, filters),
        "issues": fetch_all(
            conn, "SELECT category, priority, title, occurrences, suggestion "
                  "FROM issues ORDER BY CASE priority WHEN 'high' THEN 0 "
                  "WHEN 'medium' THEN 1 ELSE 2 END, occurrences DESC LIMIT 30"),
        "lessons": fetch_all(
            conn, "SELECT kind, pattern, recommended_cli, recommended_model, "
                  "confidence, status FROM lessons "
                  "ORDER BY confidence DESC LIMIT 30"),
        "lessons_recent": fetch_all(
            conn, "SELECT kind, pattern, recommended_cli, recommended_model, "
                  "confidence, status FROM lessons "
                  "ORDER BY COALESCE(updated_at, created_at) DESC LIMIT 10"),
        "sessions_recent": fetch_all(
            conn, "SELECT session_key, cli, project, model, started_at, ended_at, "
                  "status, message_count, tool_call_count FROM sessions "
                  "ORDER BY started_at DESC LIMIT 20"),
    }


def render_trend_chart(trend: dict, width: int = 40, bar: str = "█",
                       empty_char: str = "·") -> str:
    """把 `failure_trend` 的数据渲染成 ASCII 失败趋势图（纯函数，不读库）。

    每天一行柱：失败量最大的天撑满 `width`，其余按比例缩放，一眼看出失败在哪天
    抬头；末尾附 error_type × 天 的分类矩阵（按总量降序）。空输入返回占位串而不崩。
    """
    series = trend.get("series") or []
    days = trend.get("days") or []
    by_error = trend.get("by_error_type") or {}
    if not series:
        return "失败趋势：时间窗内无任务，暂无可显示的数据。"
    max_fail = max((r["fail"] for r in series), default=0)
    lines = ["失败趋势（█=当日失败量，柱长按峰值等比缩放）："]
    for r in series:
        n = round(r["fail"] / max_fail * width) if max_fail else 0
        barstr = (bar * n) if n else (empty_char if r["fail"] == 0 else bar)
        lines.append(f"{r['d']} |{barstr}| fail={r['fail']} ok={r['ok']} tasks={r['tasks']}")
    if by_error:
        lines += ["", "失败分类趋势（error_type × 天）："]
        cols = "  ".join(d[5:] or d for d in days)
        lines.append(f"{'error_type'.ljust(20)} {cols}")
        for et in sorted(by_error, key=lambda k: -sum(by_error[k].values())):
            counts = "  ".join(str(by_error[et].get(d, 0)) for d in days)
            lines.append(f"{et[:20].ljust(20)} {counts}")
    return "\n".join(lines)


def to_markdown(summary: dict) -> str:
    k = summary["kpi"]
    lines = [
        f"# Agent CLI 执行看板报告",
        f"",
        f"- 生成时间：{summary['generated_at']}",
        f"- 任务总数：{k['tasks']}  成功率：{k['success_rate']}  失败率：{k['failure_rate']}",
        f"- 平均耗时：{k['avg_duration_ms']} ms  最长：{k['max_duration_ms']} ms",
        f"- 状态分布：{k['status_breakdown']}",
        "",
        "## 失败 TopN（按错误类型）",
    ]
    for r in k["failure_top"]:
        lines.append(f"- `{r['error_type']}` × {r['n']}")
    st = summary.get("states") or {}
    roll = st.get("rollup") or {}
    if roll:
        lines += ["", "## 九态汇总（分母只算终态）"]
        labels = errors.STATUS_LABEL
        lines.append("- " + "  ".join(
            f"{labels.get(s, s)}:{n}" for s, n in roll["by_status"].items()))
        lines.append(f"- 终态 {roll['terminal']} / 总 {roll['total']}，"
                     f"成功率（终态口径）：{roll['terminal_rate']}")
    if st.get("stalled_queue"):
        lines += ["", "## 排队卡口（计划了却没跑起来）"]
        for r in st["stalled_queue"][:10]:
            title = scrub_paths(r.get("title") or r.get("instruction_head") or "")
            lines.append(f"- [{r['cli']}] {title}（queued_at={r.get('queued_at') or '-'}）")
    if st.get("repeat_waste"):
        lines += ["", "## 重复调用浪费点"]
        for r in st["repeat_waste"][:10]:
            lines.append(f"- `{scrub_paths(str(r['tool_name']))}` × {r['times']} 次"
                         f"（错误 {r['errors']}）← {scrub_paths(str(r['sample'] or ''))[:60]}")
    if st.get("recurring_failures"):
        lines += ["", "## 同类复发（教训该沉淀的地方）"]
        for r in st["recurring_failures"][:10]:
            state = "已自愈" if r["resolved"] else "仍未解决"
            lines.append(f"- {state}：`{scrub_paths(str(r['sample'] or ''))[:50]}` "
                         f"失败 {r['fails']} 次（{scrub_paths(str(r['error_types'] or ''))[:60]}）")
    lines += ["", "## 模型调用分布"]
    for r in k["model_usage"][:12]:
        lines.append(f"- {r['model']}（{r['endpoint_kind']}）× {r['n']}，错误 {r['errs']}，"
                     f"tok in/out {r['in_tok'] or 0}/{r['out_tok'] or 0}")
    lines += ["", "## CLI 使用分布"]
    for r in k["cli_usage"]:
        lines.append(f"- {r['cli']} × {r['n']}")
    strat = summary.get("strategy") or []
    if strat:
        lines += ["", "## 策略效果对比（终态口径，按 task_type/model/profile）"]
        for r in strat[:12]:
            label = "/".join(x for x in (r["task_type"], r["model"], r["prompt_profile"]) if x) or "(未标注)"
            lines.append(f"- {label}：终态 {r['terminal']} 成功 {r['success']} "
                         f"（{r['success_rate']:.0%}），均耗 {r['avg_duration_ms']}ms")
    lines += ["", "## 问题归因（七类）"]
    for r in summary["issues"]:
        lines.append(f"- **[{r['category']}/{r['priority']}]** {scrub_paths(r['title'])}"
                     f"（{r['occurrences']} 次）→ {r['suggestion']}")
    lines += ["", "## 经验沉淀（candidate，待审）"]
    for r in summary["lessons"]:
        lines.append(f"- ({r['confidence']}) {scrub_paths(r['pattern'])} → "
                     f"cli={r['recommended_cli'] or '-'} model={r['recommended_model'] or '-'}")
    lines += ["", "## 每日趋势"]
    for r in summary["trend"]:
        lines.append(f"- {r['d']}: {r['tasks']} 任务 / 成功 {r['ok']} / 失败 {r['fail']}")
    lines += ["", "## 失败趋势可视化", "",
              render_trend_chart(summary.get("failure_trend") or {})]
    return "\n".join(lines) + "\n"


def to_csv(conn, table: str) -> str:
    allowed = {"sessions", "tasks", "tool_calls", "model_calls", "events",
               "issues", "lessons"}
    if table not in allowed:
        raise ValueError(f"table must be one of {sorted(allowed)}")
    rows = fetch_all(conn, f"SELECT * FROM {table} LIMIT 5000")
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for r in rows:
            writer.writerow({k2: scrub_paths(str(v)) if isinstance(v, str) else v
                             for k2, v in r.items()})
    return buf.getvalue()


def trend_csv(trend: dict) -> str:
    """把 `failure_trend` 数据渲染成宽表 CSV（纯函数）：每天一行，
    列为 `date,tasks,ok,fail,<error_type>...`，error_type 列按名稳定排序。

    宽表保证每行列数一致（下游 csv.DictReader 对列数不齐很脆）；当天无该类失败补 0；
    空数据只出基础四列表头。与看板 failure_trend 同一口径，导出数字可对账。
    """
    series = trend.get("series") or []
    by_et = trend.get("by_error_type") or {}
    ets = sorted(by_et)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["date", "tasks", "ok", "fail", *ets])
    for r in series:
        writer.writerow([r["d"], r["tasks"], r["ok"], r["fail"],
                         *[by_et[e].get(r["d"], 0) for e in ets]])
    return buf.getvalue()


def generate(conn, out_dir: Path, kinds: tuple[str, ...] = ("md", "json"),
             filters: dict | None = None) -> list[Path]:
    """生成报告文件并登记 reports 表，返回落盘路径。"""
    summary = build_summary(conn, filters)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    if "md" in kinds:
        p = out_dir / f"board_report_{stamp}.md"
        p.write_text(to_markdown(summary), encoding="utf-8")
        paths.append(p)
    if "json" in kinds:
        p = out_dir / f"board_report_{stamp}.json"
        p.write_text(dumps(summary), encoding="utf-8")
        paths.append(p)
    insert_report(conn, {
        "report_id": f"rep-{stamp}", "kind": ",".join(kinds),
        "generated_at": now_iso(), "window_start": "", "window_end": "",
        "path": ";".join(str(x) for x in paths),
        "summary_json": dumps({"tasks": summary["kpi"]["tasks"]}),
    })
    conn.commit()
    return paths


def refresh(conn) -> dict:
    """分析四连：状态收口 → 归因 → 经验 → 摘要（供 ingest 后与 Web 首页调用）。

    状态收口必须在归因之前：重复调用打标、结果相关性、僵死 running 改判都会改变
    issues/kpi 读到的事实，顺序颠倒会让同一份数据两次分析给出不同结论。
    """
    state_stats = states.reconcile(conn)
    issue_n = analyze_issues(conn)
    lesson_n = extract_lessons(conn)
    return {"states": state_stats, "issues": issue_n, "lessons": lesson_n}
