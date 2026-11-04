"""运行记录：每次自动迭代一条 JSONL，周报与复盘都从这里复算。

口径（与 agentops/runs.py 一致）：
    * outcome: ok / failed / denied / rolled_back / retry；
    * "一次通过" = 同一 task 的第一条**非 retry** 记录就是 ok；
    * retry = 瞬时故障重排，不计入任何分母（不惩罚一次通过率）；
    * 安全违规不在这里判定，只记录门禁产物路径。
"""
from __future__ import annotations

import argparse
import os
import sys
import time

from agentops_hub import util

OUTCOMES = ("ok", "failed", "denied", "rolled_back", "retry")


def runs_path(pid: str) -> str:
    return os.path.join(util.STATE, pid, "agent_runs.jsonl")


def record_run(pid: str, task: str, outcome: str, **fields) -> dict:
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome 必须是 {OUTCOMES}，实得 {outcome!r}")
    if not task:
        raise ValueError("task 不能为空：没有任务 id 的记录无法算一次通过率")
    row = {
        "ts": round(time.time(), 3),
        "project": pid,
        "task": str(task),
        "outcome": outcome,
        "base": fields.get("base", ""),
        "commit": fields.get("commit", ""),
        "tier": fields.get("tier", ""),
        "branch": fields.get("branch", ""),
        "gates": fields.get("gates", []),
        "guard": fields.get("guard", ""),
        "note": fields.get("note", ""),
        "dry_run": bool(fields.get("dry_run", False)),
    }
    util.append_jsonl(runs_path(pid), row)
    return row


def read_runs(pid: str) -> list:
    rows, _ = util.read_jsonl(runs_path(pid))
    return rows


def metrics(rows: list) -> dict:
    """五指标：一次通过率 / 门禁通过率 / 回退数 / 拒绝数 / 总轮次。"""
    real = [r for r in rows if not r.get("dry_run") and r.get("outcome") != "retry"]
    first: dict = {}
    for r in real:
        first.setdefault(r["task"], r["outcome"])
    total = len(real)
    ok = sum(1 for r in real if r["outcome"] == "ok")
    return {
        "runs": total,
        "first_pass_rate": (sum(1 for v in first.values() if v == "ok")
                            / len(first)) if first else None,
        "gate_pass_rate": (ok / total) if total else None,
        "rolled_back": sum(1 for r in real if r["outcome"] == "rolled_back"),
        "denied": sum(1 for r in real if r["outcome"] == "denied"),
        "failed": sum(1 for r in real if r["outcome"] == "failed"),
        "tasks": len(first),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="agentops_hub 运行记录")
    parser.add_argument("--project", required=True)
    parser.add_argument("--record", nargs=2, metavar=("TASK", "OUTCOME"))
    parser.add_argument("--note", default="")
    parser.add_argument("--metrics", action="store_true")
    args = parser.parse_args(argv)
    if args.record:
        row = record_run(args.project, args.record[0], args.record[1],
                         note=args.note)
        print(f"RUN_RECORDED {row['task']} {row['outcome']}")
        return 0
    import json
    print(json.dumps(metrics(read_runs(args.project)),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())