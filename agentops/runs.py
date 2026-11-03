"""运行记录：每次 Agent 迭代一条 JSONL，周报与复盘都从这里复算。

为什么要它
    `doc/09 §11.2` 定了五个指标（一次通过率 / 门禁通过率 / 安全违规 / 返工原因 /
    证据完整率），但全靠人手记。记在会话里等于没记 —— 换个人、换台机器就归零。
    这里把“这一轮跑了什么、改了哪些文件、门禁过没过、有没有回退”落成机器可读
    事实，周报只做聚合，不重新编数字。

口径（写进 doc/13，改口径必须同步这里）
    * `outcome`：ok（门禁全绿且无回退）/ failed（门禁红）/ denied（guard 拒绝）/
      rolled_back（已回退）。
    * “一次通过”= 同一个 task 的第一条记录就是 ok（同一 task 的后续记录都是返工）。
    * 安全违规不在这里判定：只读 `data/logs/fire_regression_metrics.json` 等
      产物，绝不自己算安全结论。
"""
import argparse
import json
import os
import sys
import time

from agentops import paths

RUNS = os.path.join(paths.TEAM_DIR, "agent_runs.jsonl")
OUTCOMES = ("ok", "failed", "denied", "rolled_back")


def record_run(task, outcome, path=RUNS, **fields):
    """追加一条运行记录并返回它；path 与读路径同源，避免 --file 只读不写。"""
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome 必须是 {OUTCOMES}，实得 {outcome!r}")
    if not task:
        raise ValueError("task 不能为空：没有任务 id 的记录无法做一回通过率")
    row = {
        "ts": round(time.time(), 3),
        "task": str(task),
        "outcome": outcome,
        "base": fields.get("base", ""),
        "commit": fields.get("commit", ""),
        "tier": fields.get("tier", ""),
        "gate_steps": list(fields.get("gate_steps") or []),
        "rc": int(fields.get("rc", 0)),
        "duration_s": round(float(fields.get("duration_s", 0.0)), 1),
        "changed_files": list(fields.get("changed_files") or []),
        "evidence": fields.get("evidence", ""),
        "note": fields.get("note", ""),
    }
    paths.append_jsonl(path, row)
    return row


def summarize(rows):
    """把运行记录聚合成周报口径（纯函数，便于单测）。"""
    by_task = {}
    for row in rows:
        by_task.setdefault(row.get("task", ""), []).append(row)
    tasks = len(by_task)
    first_pass = 0
    for task_rows in by_task.values():
        ordered = sorted(task_rows, key=lambda r: r.get("ts", 0))
        if ordered and ordered[0].get("outcome") == "ok":
            first_pass += 1
    total = len(rows)
    ok = sum(1 for r in rows if r.get("outcome") == "ok")
    denied = sum(1 for r in rows if r.get("outcome") == "denied")
    rolled_back = sum(1 for r in rows if r.get("outcome") == "rolled_back")
    with_evidence = sum(1 for r in rows
                        if r.get("outcome") == "ok" and r.get("evidence"))
    return {
        "runs": total,
        "tasks": tasks,
        "ok": ok,
        "denied": denied,
        "rolled_back": rolled_back,
        "first_pass_tasks": first_pass,
        "first_pass_rate": round(first_pass / tasks, 3) if tasks else 0.0,
        "gate_pass_rate": round(ok / total, 3) if total else 0.0,
        "evidence_rate": round(with_evidence / ok, 3) if ok else 0.0,
    }


def load(path=RUNS):
    rows, bad = paths.read_jsonl(path)
    return rows, bad


def _split_values(values):
    """可重复参数与逗号分隔混用（`--evidence a --evidence b,c`）。"""
    out = []
    for chunk in values or []:
        out.extend(part.strip() for part in chunk.split(",") if part.strip())
    return out


def main(argv=None):
    """CLI：`python3 -m agentops.runs --summary`（周报与测试共用同一口径）。"""
    parser = argparse.ArgumentParser(description="Agent 迭代运行记录")
    parser.add_argument("--file", default=RUNS, help="运行记录路径")
    parser.add_argument("--summary", action="store_true", help="打印聚合指标")
    parser.add_argument("--record", nargs=2, metavar=("TASK", "OUTCOME"),
                        help="追加一条记录（outcome ∈ %s）" % (OUTCOMES,))
    # 证据/改动/分级是周报“证据完整率”的输入。缺了这些入口，CLI 记录的
    # 每一轮都会被算成“无证据”，指标会把“工具没入口”误报成“Agent 没留证据”。
    parser.add_argument("--evidence", action="append", default=[], metavar="PATH",
                        help="证据路径，可重复或逗号分隔")
    parser.add_argument("--changed-files", action="append", default=[], metavar="PATH",
                        help="改动文件，可重复或逗号分隔")
    parser.add_argument("--tier", choices=("", "auto", "confirm", "human"),
                        default="", help="guard 分级（可空）")
    parser.add_argument("--gate-step", action="append", default=[], metavar="NAME",
                        help="已跑的门禁步骤，可重复")
    parser.add_argument("--note", default="")
    args = parser.parse_args(argv)

    if args.record:
        row = record_run(
            args.record[0], args.record[1], path=args.file,
            evidence=",".join(_split_values(args.evidence)),
            changed_files=_split_values(args.changed_files),
            tier=args.tier,
            gate_steps=_split_values(args.gate_step),
            note=args.note)
        print(f"RECORDED task={row['task']} outcome={row['outcome']}")
        return 0

    rows, bad = load(args.file)
    summary = summarize(rows)
    if args.summary:
        summary["bad_lines"] = bad
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return 0
    print(f"RUNS={summary['runs']} TASKS={summary['tasks']} "
          f"FIRST_PASS={summary['first_pass_rate']} "
          f"GATE_PASS={summary['gate_pass_rate']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
