"""自迭代编排器：采集 → 蒸馏 → 排卡 → 隔离执行 → 门禁 → 发布/回滚 → 记录。

全自动口径（用户已确认 2b）：
    * 评测通过即自动 ff-merge + 热重载，无人工审批环节；
    * 安全边界不靠审批靠不变量：human 级路径/内容红线/测试放宽由 guard 必拒，
      golden 评测集（含 >=6 条 must-deny）每轮开跑前先自证仍然成立；
    * 治理文件（本包代码/策略/评测/契约）执行前后哈希比对，被改即还原并拒绝；
    * 任何失败都有回滚网：worktree 丢弃 / git revert / 配置快照还原。

用法：
    python3 -m agentops_hub.loop --check                 # 只体检不执行
    python3 -m agentops_hub.loop --project agent_tools --dry-run
    python3 -m agentops_hub.loop --all --max-cards 2     # systemd timer 入口
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys

import yaml

from agentops_hub import (config, evals, executor, extract, lessons, plan,
                          release, runs, util)


def check_all() -> int:
    """体检：项目登记 / 仓库 / 任务卡 / 教训库 / 评测集，全部只读。

    单项目读数失败一律折成一行 FAIL 继续跑：`projects.yaml` 里 backlog 指错时
    曾经直接抛 ScannerError 把整轮体检变成崩栈，调用方就再也拿不到其余项目的结论
    （教训 HC-10）。
    """
    problems = []
    caught = (ValueError, OSError, KeyError, yaml.YAMLError)
    try:
        projects = config.load_projects()
    except caught as exc:
        # 登记表本身写坏时更要出声：它是唯一一个"坏一次、所有项目都读不到"的入口。
        projects = {}
        problems.append(f"projects.yaml: {exc}")
    for pid, proj in projects.items():
        try:
            config.assert_repo(proj)
        except RuntimeError as exc:
            problems.append(str(exc))
        try:
            plan.load(util.p(proj.backlog))
        except caught as exc:
            problems.append(f"{pid} backlog: {exc}")
        try:
            data = lessons.load(util.p(proj.lessons))
            for p in lessons.check(data, proj.repo):
                problems.append(f"{pid} lessons: {p}")
        except caught as exc:
            problems.append(f"{pid} lessons: {exc}")
    report = evals.run_suite()
    if not report["ok"]:
        problems.append(f"评测集未通过: failed={len(report['failed'])} "
                        f"min_deny_ok={report['min_deny_ok']}")
    for p in problems:
        print(f"FAIL {p}")
    print(f"CHECK_{'OK' if not problems else 'FAILED'} "
          f"projects={len(projects)} evals={report['total']} "
          f"deny={report['deny_cases']}")
    return 0 if not problems else 1


def _block(backlog: str, tid: str, note: str):
    try:
        plan.set_status(backlog, tid, "blocked", note=note)
    except ValueError:
        pass  # 已在 blocked/done 等状态时不重复推进


# 瞬时故障信号（可重试）：与观测层 hermes_board/errors.py 的归因口径对齐，
# 但控制层不反向依赖观测层，故此处只保留“重排有机会成功”的子集；
# exit=124 是 GNU timeout 的超时码。真实失败（越权/用测红/exit=1）不在此列→照旧 blocked。
TRANSIENT_MARKERS = (
    "exit=124", "timed out", "timeout", "429", "rate limit",
    "connection refused", "connection reset", "temporarily unavailable",
    "502", "503", "504", "unauthorized", "token expired",
)


def _is_transient(res: dict) -> bool:
    note = (res.get("note") or "").lower()
    return any(m in note for m in TRANSIENT_MARKERS)


def run_project(proj, dry_run: bool = False, max_cards: int = 1,
                use_llm: bool = True) -> dict:
    config.assert_repo(proj)
    backlog = util.p(proj.backlog)
    summary = {"project": proj.id, "cards": [], "candidates_added": 0}

    # 1) 采集 + 蒸馏（dry-run 不动真模型，用启发式）
    facts = extract.collect(proj)
    summary["candidates_added"] = extract.distill(
        proj, facts, use_llm=use_llm and not dry_run)

    # 2) 候选 → 补用例卡
    for cand in lessons.pending_candidates(proj.id):
        extract.append_card(backlog, extract.card_from_candidate(cand))

    # 3) 逐卡执行（dry-run 不推进状态，用 seen 防止同轮重复选同一张卡）
    seen = set()
    for _ in range(max_cards):
        data = plan.load(backlog)
        task = plan.select_next(data, max_risk="confirm")
        while task is not None and (
                task["id"] in seen
                or (dry_run and not task.get("script"))):
            # dry-run 假执行器只能跑带 script 的卡；真执行走 Hermes 不受此限
            data["tasks"] = [t for t in data["tasks"] if t["id"] != task["id"]]
            task = plan.select_next(data, max_risk="confirm")
        if task is None:
            break
        tid = task["id"]
        seen.add(tid)
        order = plan.write_order(task, config.state_dir(proj.id, "orders"),
                                 proj)
        if not dry_run:
            if task["status"] == "backlog":
                plan.set_status(backlog, tid, "planned")
            plan.set_status(backlog, tid, "in_progress")

        res = executor.execute(proj, task, order, dry_run=dry_run)
        branch = res.get("branch")
        worktree = res.get("worktree")
        base = res.get("base", "")
        card_result = {"task": tid, "status": res["status"],
                       "note": res.get("note", "")}

        if res["status"] in ("error", "nochange", "denied"):
            outcome = "denied" if res["status"] == "denied" else "failed"
            # 瞬时故障（超时/限流/鉴权/网络）不永久钉死：未达上限则重排回 planned，
            # 本轮 seen 已记住该卡不会原地重试，下个 tick 再试；达上限才 block。
            if res["status"] == "error" and not dry_run and _is_transient(res):
                if plan.requeue_transient(backlog, tid, res.get("note", "")) == "retry":
                    runs.record_run(proj.id, tid, "retry", base=base,
                                    branch=branch or "", note=res.get("note", ""),
                                    dry_run=dry_run)
                    executor.cleanup(proj, branch, worktree)
                    card_result["status"] = "retry"
                    summary["cards"].append(card_result)
                    continue
            if not dry_run:
                _block(backlog, tid, res.get("note") or res["status"])
            runs.record_run(proj.id, tid, outcome, base=base, branch=branch or "",
                            note=res.get("note", ""), dry_run=dry_run)
            executor.cleanup(proj, branch, worktree)
            summary["cards"].append(card_result)
            continue

        # 4) 门禁 + 守卫（在 worktree 里，主分支尚未受影响）
        gates = release.run_gates(proj, worktree)
        verdict = release.guard_check(proj, worktree, base)
        card_result["guard"] = verdict["verdict"]
        if not release.gates_ok(gates) or verdict["verdict"] != "ok":
            outcome = ("denied" if verdict["verdict"] == "deny" else "failed")
            note = (f"guard={verdict['verdict']} "
                    f"missing={verdict['missing_trailers']} "
                    f"redlines={verdict['content_violations']}"
                    if outcome == "denied" else
                    "gates: " + "; ".join(
                        f"{g['cmd']} exit={g['exit']}" for g in gates
                        if g["exit"] != 0))
            if not dry_run:
                _block(backlog, tid, note[:500])
            runs.record_run(proj.id, tid, outcome, base=base, branch=branch,
                            tier=verdict["tier"], gates=gates,
                            guard=verdict["verdict"], note=note[:800],
                            dry_run=dry_run)
            executor.cleanup(proj, branch, worktree)
            card_result["status"] = outcome
            card_result["note"] = note[:300]
            summary["cards"].append(card_result)
            continue

        # 5) 发布（dry-run 到此为止：已证明门禁+守卫全绿，不碰主分支）
        if dry_run:
            runs.record_run(proj.id, tid, "ok", base=base, branch=branch,
                            tier=verdict["tier"], gates=gates, guard="ok",
                            note="dry-run 全绿，未合并", dry_run=True)
            executor.cleanup(proj, branch, worktree)
            card_result["status"] = "ok(dry-run)"
            summary["cards"].append(card_result)
            continue

        pub = release.publish(proj, branch, base)
        if pub["status"] == "ok":
            plan.set_status(backlog, tid, "review")
            plan.set_status(backlog, tid, "done")
            runs.record_run(proj.id, tid, "ok", base=base,
                            commit=pub.get("commit", ""), branch=branch,
                            tier=verdict["tier"], gates=gates, guard="ok")
            # 补用例卡完成 → 候选晋升正式教训库
            if task.get("origin"):
                case = (task.get("evidence") or [""])[0]
                if case and os.path.exists(os.path.join(proj.repo, case)):
                    try:
                        lessons.promote(proj.id, util.p(proj.lessons),
                                        task["origin"], case=case,
                                        evidence=case)
                    except (KeyError, ValueError):
                        pass
            card_result["status"] = "done"
        else:
            outcome = ("rolled_back" if pub["status"] == "rolled_back"
                       else "failed")
            _block(backlog, tid, pub.get("note", "")[:500])
            runs.record_run(proj.id, tid, outcome, base=base,
                            commit=pub.get("commit", ""), branch=branch,
                            gates=gates, note=pub.get("note", "")[:800])
            card_result["status"] = outcome
            card_result["note"] = pub.get("note", "")[:300]
        executor.cleanup(proj, branch, worktree)
        summary["cards"].append(card_result)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="agentops_hub 自迭代编排器")
    parser.add_argument("--project", help="项目 id（projects.yaml 登记）")
    parser.add_argument("--all", action="store_true", help="遍历全部启用项目")
    parser.add_argument("--dry-run", action="store_true",
                        help="假执行器 + 不合并，只验证闭环与门禁")
    parser.add_argument("--max-cards", type=int, default=1)
    parser.add_argument("--no-llm", action="store_true",
                        help="蒸馏只用启发式，不调 Hermes")
    parser.add_argument("--check", action="store_true", help="只体检不执行")
    args = parser.parse_args(argv)

    if args.check:
        return check_all()
    if not args.project and not args.all:
        parser.error("需要 --project 或 --all（体检用 --check）")

    # 执行轮会建 order、改卡状态、写 state/last_*.json ⇒ 与 plan --set 同规矩：
    # 根没被 AGENTOPS_HUB 显式钉住就不开工（`FC-38`，形状见 docs/12 §12.3）。
    try:
        util.require_explicit_hub("loop 执行轮（建单/改状态/写 state）")
    except util.HubRootUnpinned as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 4

    os.makedirs(util.STATE, exist_ok=True)
    lock_path = os.path.join(util.STATE, "loop.lock")
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("LOOP_BUSY: 已有闭环在跑", file=sys.stderr)
            return 3

        # 每轮先自证守卫仍然"放行正常/挡住越权"，评测红则整轮不跑
        report = evals.run_suite()
        if not report["ok"]:
            print("LOOP_ABORT: golden 评测集未通过，守卫不可信", file=sys.stderr)
            util.write_json(os.path.join(util.STATE, "last_evals.json"), report)
            return 2
        util.write_json(os.path.join(util.STATE, "last_evals.json"), report)

        projects = config.load_projects()
        pids = sorted(projects) if args.all else [args.project]
        summaries = []
        exit_code = 0
        for pid in pids:
            proj = projects.get(pid)
            if proj is None or not proj.enabled:
                print(f"SKIP {pid}: 未登记或已停用")
                continue
            try:
                summary = run_project(proj, dry_run=args.dry_run,
                                      max_cards=args.max_cards,
                                      use_llm=not args.no_llm)
            except (RuntimeError, ValueError, KeyError) as exc:
                summary = {"project": pid, "error": str(exc)}
                exit_code = 1
            summaries.append(summary)
            print(json.dumps(summary, ensure_ascii=False))
        util.write_json(os.path.join(util.STATE, "last_loop.json"),
                        {"summaries": summaries, "dry_run": args.dry_run})
        return exit_code


if __name__ == "__main__":
    sys.exit(main())