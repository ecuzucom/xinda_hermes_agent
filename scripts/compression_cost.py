#!/usr/bin/env python3
"""统计本地模型的「上下文压缩」到底吃掉多少算力（有效算力利用率的分母口径）。

为什么需要
    压缩调用与被压缩的会话共用同一个推理槽（`OLLAMA_NUM_PARALLEL=1`），
    所以 `aux_call_duration_ms` 与任务推理时长是同一份显存/同一段时间，
    不拆开看就会把「卡在压缩」误读成「模型慢」。2026-11-05 实测单条 aux 调用 292–313s，
    整天有 5 次 `reached its total ceiling after 600s`，却没人算过合计占比。

口径
    * 只读 `~/.hermes/profiles/<role>/logs/agent.log`，不改任何配置；
    * 一条 `context compression attempt telemetry` = 一次压缩尝试（JSON 在行尾）；
    * `ceiling` 行按 session id 归并（同一会话可多次撞顶）；
    * 时间一律按日志本地时间戳的日期分桶。

用法
    python3 scripts/compression_cost.py                 # 全部 profile 汇总
    python3 scripts/compression_cost.py --since 2026-11-05 --json
退出码: 0 = 正常（含无数据）；2 = 路径/参数错误
"""
import argparse
import glob
import json
import os
import re

TELEMETRY = "context compression attempt telemetry: "
CEILING_RE = re.compile(r"Context compression reached its total ceiling after ([0-9.]+)s")
# 任务推理墙钟时长：压缩与被压缩的会话共用同一个推理槽，只有把两边都数出来，
# 「压缩占比」才是个可复算的比值，而不是凭印象。
TASK_LATENCY_RE = re.compile(r"API call #\d+:.*?\blatency=([0-9.]+)s")
TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}) ")


def _iter(lines):
    for line in lines:
        hit = TS_RE.match(line)
        day = hit.group(1) if hit else ""
        if TELEMETRY in line:
            payload = line.split(TELEMETRY, 1)[1].strip()
            try:
                row = json.loads(payload)
            except ValueError:
                continue
            yield day, "attempt", row
        else:
            ceiling = CEILING_RE.search(line)
            if ceiling:
                yield day, "ceiling", {"ceiling_s": float(ceiling.group(1))}
                continue
            task = TASK_LATENCY_RE.search(line)
            if task:
                yield day, "task", {"task_s": float(task.group(1))}


def summarize(profile_root=None, since=None):
    root = profile_root or os.path.expanduser("~/.hermes/profiles")
    logs = sorted(glob.glob(os.path.join(root, "*/logs/agent.log")))
    if not logs:
        return {"profiles": 0, "days": {}, "note": "没找到 profile 日志"}
    days = {}
    for path in logs:
        role = os.path.basename(os.path.dirname(os.path.dirname(path)))
        with open(path, encoding="utf-8", errors="replace") as fh:
            for day, kind, row in _iter(fh):
                if since and day and day < since:
                    continue
                bucket = days.setdefault(day or "unknown", {})
                stats = bucket.setdefault(role, {"attempts": 0, "aux_s": 0.0,
                                                 "committed": 0, "ceiling_events": 0,
                                                 "ceiling_s": 0.0,
                                                 "task_calls": 0, "task_s": 0.0})
                if kind == "attempt":
                    stats["attempts"] += 1
                    stats["aux_s"] += (row.get("aux_call_duration_ms") or 0) / 1000.0
                    if row.get("commit_status") == "committed":
                        stats["committed"] += 1
                elif kind == "ceiling":
                    stats["ceiling_events"] += 1
                    stats["ceiling_s"] += row["ceiling_s"]
                else:
                    stats["task_calls"] += 1
                    stats["task_s"] += row["task_s"]
    return {"profiles": len(logs), "days": days}


def _totals(days):
    attempts = aux_s = ceilings = ceiling_s = task_calls = task_s = 0
    for roles in days.values():
        for stats in roles.values():
            attempts += stats["attempts"]
            aux_s += stats["aux_s"]
            ceilings += stats["ceiling_events"]
            ceiling_s += stats["ceiling_s"]
            task_calls += stats.get("task_calls", 0)
            task_s += stats.get("task_s", 0.0)
    busy = aux_s + task_s
    return {"attempts": attempts, "aux_total_s": round(aux_s, 1),
            "ceiling_events": ceilings, "ceiling_wait_total_s": round(ceiling_s, 1),
            "task_calls": task_calls, "task_total_s": round(task_s, 1),
            # 下界口径：task_s 里含并发排队等来的墙钟（`OLLAMA_NUM_PARALLEL=1` 时
            # 墙钟≈并发数×自身计算，`HC-28`），分母被抬高 ⇒ 压缩真实占比只会更高不会更低
            "compression_share_of_inference_pct": round(aux_s / busy * 100, 1) if busy else 0.0}


def main(argv=None):
    parser = argparse.ArgumentParser(description="压缩算力成本统计（只读）")
    parser.add_argument("--profile-root", default=os.path.expanduser("~/.hermes/profiles"))
    parser.add_argument("--since", help="只看该日期（YYYY-MM-DD）起的日志")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if not os.path.isdir(args.profile_root):
        print(f"ERROR: profile 根不存在: {args.profile_root}")
        return 2
    if args.since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.since):
        print("ERROR: --since 要 YYYY-MM-DD")
        return 2

    report = summarize(profile_root=args.profile_root, since=args.since)
    report["totals"] = _totals(report.get("days", {}))
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
        return 0
    print(f"profiles={report['profiles']}")
    for day in sorted(report["days"]):
        totals = _totals({day: report["days"][day]})
        roles = ", ".join(f"{r}:{v['attempts']}次/{round(v['aux_s'])}s"
                          for r, v in sorted(report["days"][day].items())
                          if v["attempts"] or v["ceiling_events"])
        if not roles:
            roles = f"task_only={totals['task_calls']}calls"
        print(f"{day} attempts={totals['attempts']} aux_s={totals['aux_total_s']} "
              f"ceiling={totals['ceiling_events']}({totals['ceiling_wait_total_s']}s) "
              f"task_s={totals['task_total_s']} share={totals['compression_share_of_inference_pct']}% "
              f"| {roles}")
    print("COMPRESS_COST_OK " + json.dumps(report["totals"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
