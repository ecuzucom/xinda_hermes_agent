"""周报：从 runs.jsonl / 教训库 / 自升级历史复算指标，产出 markdown。

口径与 runs.metrics 一致；周报只做聚合，不重新编数字。
产物：state/reports/weekly-YYYY-MM-DD.md（同时打印到 stdout 供飞书转发）。
"""
from __future__ import annotations

import argparse
import datetime
import os
import sys

from agentops_hub import config, lessons, runs, util


def _fmt_rate(v):
    return f"{v * 100:.1f}%" if isinstance(v, (int, float)) else "n/a"


def build_report(days: int = 7) -> str:
    today = datetime.date.today()
    cutoff = (datetime.datetime.now()
              - datetime.timedelta(days=days)).timestamp()
    lines = [f"# Agent 自迭代周报（{today.isoformat()}，近 {days} 天）", ""]
    projects = config.load_projects()
    for pid, proj in projects.items():
        rows = [r for r in runs.read_runs(pid) if r.get("ts", 0) >= cutoff]
        m = runs.metrics(rows)
        lines += [f"## 项目 {pid}", "",
                  f"- 迭代轮次: {m['runs']}（任务 {m['tasks']} 个）",
                  f"- 一次通过率: {_fmt_rate(m['first_pass_rate'])}",
                  f"- 门禁通过率: {_fmt_rate(m['gate_pass_rate'])}",
                  f"- 回退: {m['rolled_back']} · 守卫拒绝: {m['denied']} "
                  f"· 失败: {m['failed']}"]
        try:
            data = lessons.load(util.p(proj.lessons))
            pending = lessons.pending_candidates(pid)
            lines.append(f"- 正式教训: {len(data['lessons'])} 条 · "
                         f"待钉住候选: {len(pending)} 条")
        except (ValueError, OSError):
            lines.append("- 教训库: 读取失败（见 loop --check）")
        bad = [r for r in rows if r.get("outcome") != "ok"][-5:]
        if bad:
            lines.append("- 最近未通过:")
            lines += [f"  - {r['task']} {r['outcome']}: "
                      f"{(r.get('note') or '')[:120]}" for r in bad]
        lines.append("")
    hist, _ = util.read_jsonl(os.path.join(util.STATE, "selfupdate",
                                           "history.jsonl"))
    recent = [h for h in hist if h.get("ts", 0) >= cutoff]
    lines += ["## 运行时自升级", ""]
    if recent:
        lines += [f"- {h['tool']}: {h.get('from')} → {h.get('to')} "
                  f"({h['status']})" for h in recent[-10:]]
    else:
        lines.append("- 本周期无升级动作")
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="agentops_hub 周报")
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--save", action="store_true", help="落盘 state/reports/")
    args = parser.parse_args(argv)
    text = build_report(args.days)
    print(text)
    if args.save:
        path = os.path.join(util.STATE, "reports",
                            f"weekly-{datetime.date.today().isoformat()}.md")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
        print(f"REPORT_SAVED {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())