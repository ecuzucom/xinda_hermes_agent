"""报告层：把看板数据导出为 Markdown / JSON / CSV。

报告只引用指纹与短摘要（库里本来就不存原文），输出前再过一次 scrub_paths，
保证开源仓库与分享场景不带本机拓扑。
"""
from __future__ import annotations

import csv
import io
import time
from pathlib import Path

from .kpi import daily_trend, kpi
from .issues import analyze as analyze_issues
from .lessons import extract as extract_lessons
from .store import fetch_all, insert_report
from .util import dumps, now_iso, scrub_paths


def build_summary(conn) -> dict:
    """一次性拉齐看板核心数据（Web 首页与报告共用）。"""
    return {
        "generated_at": now_iso(),
        "kpi": kpi(conn),
        "trend": daily_trend(conn),
        "issues": fetch_all(
            conn, "SELECT category, priority, title, occurrences, suggestion "
                  "FROM issues ORDER BY CASE priority WHEN 'high' THEN 0 "
                  "WHEN 'medium' THEN 1 ELSE 2 END, occurrences DESC LIMIT 30"),
        "lessons": fetch_all(
            conn, "SELECT kind, pattern, recommended_cli, recommended_model, "
                  "confidence, status FROM lessons "
                  "ORDER BY confidence DESC LIMIT 30"),
        "sessions_recent": fetch_all(
            conn, "SELECT session_key, cli, project, model, started_at, ended_at, "
                  "status, message_count, tool_call_count FROM sessions "
                  "ORDER BY started_at DESC LIMIT 20"),
    }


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
    lines += ["", "## 模型调用分布"]
    for r in k["model_usage"][:12]:
        lines.append(f"- {r['model']}（{r['endpoint_kind']}）× {r['n']}，错误 {r['errs']}，"
                     f"tok in/out {r['in_tok'] or 0}/{r['out_tok'] or 0}")
    lines += ["", "## CLI 使用分布"]
    for r in k["cli_usage"]:
        lines.append(f"- {r['cli']} × {r['n']}")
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
    return "\n".join(lines) + "\n"


def to_csv(conn, table: str) -> str:
    allowed = {"sessions", "tasks", "tool_calls", "model_calls", "issues", "lessons"}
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


def generate(conn, out_dir: Path, kinds: tuple[str, ...] = ("md", "json")) -> list[Path]:
    """生成报告文件并登记 reports 表，返回落盘路径。"""
    summary = build_summary(conn)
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
    """分析三连：归因 → 经验 → 摘要（供 ingest 后与 Web 首页调用）。"""
    issue_n = analyze_issues(conn)
    lesson_n = extract_lessons(conn)
    return {"issues": issue_n, "lessons": lesson_n}
