"""发布层：门禁 → ff-merge → 配置快照 → 热重载 → 健康检查 → 失败回滚。

回滚口径（全自动闭环的安全网）：
    * 合并只允许 --ff-only：主分支若已前进，说明有人并行提交，放弃本轮而不是
      制造 merge commit（自动闭环不产生需要人解冲突的历史）；
    * 重载/健康检查失败：git revert 合并区间（保留历史，不用 reset --hard）
      + 还原配置文件快照 + 再跑一次 reload 让运行时回到旧配置；
    * 每一步产物都进 runs.jsonl，周报可复算回退率。
"""
from __future__ import annotations

import datetime
import os
import shutil
import time

from agentops_hub import config, guard, util


def run_gates(proj, worktree: str) -> list:
    results = []
    for cmd in proj.gates:
        results.append(util.run_cmd(cmd, cwd=worktree,
                                    timeout=proj.gate_timeout))
    return results


def gates_ok(results: list) -> bool:
    return all(r["exit"] == 0 for r in results)


def guard_check(proj, worktree: str, base: str) -> dict:
    policy = guard.load_policy(util.p(proj.policy))
    return guard.evaluate(worktree, policy, base=base)


def snapshot_configs(proj) -> str:
    """重载前备份运行时配置；返回快照目录（无 snapshots 配置则空目录）。"""
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    snap_dir = config.state_dir(proj.id, "snapshots", stamp)
    for src in proj.snapshots:
        if os.path.exists(src):
            dst = os.path.join(snap_dir, src.lstrip("/").replace("/", "__"))
            shutil.copy2(src, dst)
    return snap_dir


def restore_configs(proj, snap_dir: str) -> list:
    restored = []
    for src in proj.snapshots:
        backup = os.path.join(snap_dir, src.lstrip("/").replace("/", "__"))
        if os.path.exists(backup):
            shutil.copy2(backup, src)
            restored.append(src)
    return restored


def _run_stage(cmds: list, cwd: str, timeout: int = 300,
               retries: int = 1, delay: int = 5) -> list:
    results = []
    for cmd in cmds:
        for attempt in range(retries):
            res = util.run_cmd(cmd, cwd=cwd, timeout=timeout)
            if res["exit"] == 0 or attempt == retries - 1:
                results.append(res)
                break
            time.sleep(delay)
    return results


def publish(proj, branch: str, base: str) -> dict:
    """合并 + 热重载 + 健康检查；失败自动回滚。返回 {status, note, ...}。"""
    if not os.path.isdir(proj.repo):
        return {"status": "error", "note": "repo 不存在"}
    import subprocess
    clean = subprocess.run(["git", "-C", proj.repo, "diff-index", "--quiet",
                            "HEAD"], capture_output=True)
    if clean.returncode != 0:
        return {"status": "error", "note": "主工作区出现未提交改动，放弃合并"}
    snap_dir = snapshot_configs(proj)
    proc = subprocess.run(["git", "-C", proj.repo, "merge", "--ff-only", branch],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        return {"status": "error",
                "note": f"ff-only 合并失败（主分支已前进？）: {proc.stderr.strip()}"}
    merged = util.head_sha(proj.repo)

    reload_res = _run_stage(proj.reload, proj.repo)
    health_res = _run_stage(proj.health, proj.repo, retries=3, delay=5)
    ok = gates_ok(reload_res) and gates_ok(health_res)
    if ok:
        return {"status": "ok", "commit": merged, "snapshot": snap_dir,
                "reload": reload_res, "health": health_res}

    # ---- 回滚：revert 合并区间 + 还原配置 + 重载回旧配置 ----
    notes = []
    rev = subprocess.run(["git", "-C", proj.repo, "revert", "--no-commit",
                          f"{base}..{merged}"], capture_output=True, text=True)
    if rev.returncode == 0:
        cm = subprocess.run(["git", "-C", proj.repo, "commit", "-q", "-m",
                             f"rollback: revert agentops merge {merged[:9]}"],
                            capture_output=True, text=True)
        notes.append("git revert ok" if cm.returncode == 0
                     else f"revert commit 失败: {cm.stderr.strip()}")
    else:
        notes.append(f"revert 失败需人工介入: {rev.stderr.strip()}")
    restored = restore_configs(proj, snap_dir)
    notes.append(f"配置还原 {len(restored)} 份")
    _run_stage(proj.reload, proj.repo)
    return {"status": "rolled_back", "commit": merged,
            "snapshot": snap_dir, "reload": reload_res, "health": health_res,
            "note": "; ".join(notes)}