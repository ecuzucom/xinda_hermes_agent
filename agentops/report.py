"""迭代周报：只做聚合与呈现，不重新判定安全结论。

口径
    * 一次通过率 / 门禁通过率 / deny 次数 / 回退次数 / 证据完整率 → 来自
      `data/logs/team/agent_runs.jsonl`（`agentops.runs.summarize`）。
    * 安全违规 → **只读**回归/HIL/soak 产物；文件不存在时写“未提供”，
      绝不默认 0（“没跑”与“没问题”是两件事）。

为什么单独一个报告
    `doc/09 §11.2` 要求逐阶段记录五个指标。手工记的结果是数字永远漂亮、原因永远
    “需求不清”。这里把口径固定下来，人只负责读和决定下一张卡。
"""
import argparse
import datetime
import json
import os
import sys

from agentops import paths, runs

ARTIFACTS = {
    "fire_regression": "data/logs/fire_regression_metrics.json",
    "hil": "data/logs/hil_metrics.json",
    "soak": "data/logs/soak_metrics.json",
}


def _load_json(rel):
    path = os.path.join(paths.WS, rel)
    if not os.path.exists(path):
        return None, None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), path
    except ValueError:
        return None, path


def safety_snapshot():
    """只读三份产物；返回 [(来源, 结论, 详情)]，缺失如实标注。"""
    rows = []
    data, path = _load_json(ARTIFACTS["fire_regression"])
    if data is None:
        rows.append(("fire 回归", "未提供", "data/logs/fire_regression_metrics.json"))
    else:
        rows.append(("fire 回归",
                     f"safety_violations={data.get('safety_violations', '?')}",
                     f"n={data.get('n')} seed={data.get('seed')} "
                     f"success_rate={data.get('success_rate')}"))
    data, _ = _load_json(ARTIFACTS["hil"])
    if data is None:
        rows.append(("HIL", "未提供", "data/logs/hil_metrics.json"))
    else:
        faults = data.get("faults") or []
        passed = sum(1 for f in faults if f.get("pass"))
        rows.append(("HIL",
                     f"safety_violations={data.get('safety_violations', '?')}",
                     f"faults={passed}/{len(faults)} ts={data.get('ts', '')}"))
    data, _ = _load_json(ARTIFACTS["soak"])
    if data is None:
        rows.append(("soak", "未提供", "data/logs/soak_metrics.json"))
    else:
        rows.append(("soak",
                     f"diagnostics_error_total={data.get('diagnostics_error_total', '?')}",
                     f"duration={data.get('duration_sec')}s "
                     f"fire_cycles={data.get('fire_cycles')}"))
    return rows


def render(rows, summary, safety, generated=None):
    generated = generated or datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        f"# Agent 迭代周报（{generated}）",
        "",
        "## 1. 迭代指标",
        "| 指标 | 值 | 口径 |",
        "|---|---|---|",
        f"| 运行记录 | {summary['runs']} | data/logs/team/agent_runs.jsonl |",
        f"| 任务数 | {summary['tasks']} | 按 task 去重 |",
        f"| 一次通过率 | {summary['first_pass_rate']:.1%} | 同一 task 首条记录即 ok |",
        f"| 门禁通过率 | {summary['gate_pass_rate']:.1%} | ok / 全部运行 |",
        f"| guard 拒绝 | {summary['denied']} | outcome=denied |",
        f"| 回退 | {summary['rolled_back']} | outcome=rolled_back |",
        f"| 证据完整率 | {summary['evidence_rate']:.1%} | ok 且带 evidence |",
        "",
        "## 2. 安全面（只读产物，未跑写“未提供”）",
        "| 来源 | 结论 | 详情 |",
        "|---|---|---|",
    ]
    for source, verdict, detail in safety:
        lines.append(f"| {source} | {verdict} | {detail} |")
    lines += [
        "",
        "## 3. 本轮结论",
        "- 安全违规恒为 0 才是合格；`未提供` 表示这一轮没跑，不能当成通过。",
        "- 下一步任务从 `agentops/loop/backlog.yaml` 选卡，不在会话里临时加活。",
        "",
        "## 4. 反模式（出现即停）",
        "- 为让门禁变绿而放宽断言/删用例/改期限/关闸；",
        "- 用 `--no-verify` 跳过钩子，或在没有 `Approved-by` 的情况下合并 human 级改动；",
        "- 新增第二个 ROS MCP server、把喷放加进工具面、在 Python 侧复制限速。",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent 迭代周报")
    parser.add_argument("--out", default="")
    parser.add_argument("--runs", default=runs.RUNS)
    args = parser.parse_args(argv)

    rows, bad = runs.load(args.runs)
    summary = runs.summarize(rows)
    text = render(rows, summary, safety_snapshot())
    if bad:
        text += f"\n> 注意：运行记录里有 {bad} 行无法解析（已跳过，不参与统计）。\n"
    out = args.out or os.path.join(
        paths.TEAM_DIR, f"agent_report_{datetime.date.today().isoformat()}.md")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"AGENT_REPORT {paths.rel(out)} runs={summary['runs']} "
          f"first_pass={summary['first_pass_rate']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
