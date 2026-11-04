"""隔离执行器：git worktree + Hermes 无头改码 + 治理完整性快照。

为什么 worktree
    自动闭环绝不能污染用户正在用的工作区：所有改动发生在独立分支的独立目录，
    门禁全绿才 ff-merge 回主分支；失败只丢弃 worktree，主分支一个字节不动。

治理完整性（防"被迭代者改门禁"）
    执行前后对 hub 的治理文件（policies/evals/schemas/包代码/projects.yaml）
    做哈希比对；Agent 有 terminal 工具，理论上能用绝对路径改 hub —— 一旦发现
    变化立即从快照还原并判 denied。门禁自身永远不可被自动闭环修改。
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import shutil
import time

from agentops_hub import config, util

GOVERNANCE_GLOBS = ("policies/*.yaml", "evals/cases/*.yaml", "schemas/*.json",
                    "agentops_hub/*.py", "projects.yaml", "selfupdate.yaml")


def _tracked_clean(repo: str) -> bool:
    """只要求已跟踪文件无未提交改动；未跟踪文件不影响 worktree 隔离。"""
    import subprocess
    a = subprocess.run(["git", "-C", repo, "diff-index", "--quiet", "HEAD"],
                       capture_output=True)
    b = subprocess.run(["git", "-C", repo, "diff-index", "--cached", "--quiet",
                        "HEAD"], capture_output=True)
    return a.returncode == 0 and b.returncode == 0


def governance_files() -> list:
    import glob
    out = []
    for pattern in GOVERNANCE_GLOBS:
        out.extend(glob.glob(util.p(pattern)))
    return sorted(out)


def snapshot_integrity(pid: str, run_id: str) -> dict:
    """备份治理文件并返回 {rel: sha256}。"""
    snap_dir = os.path.join(config.state_dir(pid, "integrity"), run_id)
    hashes = {}
    for full in governance_files():
        rel = os.path.relpath(full, util.HUB)
        dst = os.path.join(snap_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(full, dst)
        with open(full, "rb") as fh:
            hashes[rel] = hashlib.sha256(fh.read()).hexdigest()
    return hashes


def verify_integrity(pid: str, run_id: str, hashes: dict) -> list:
    """比对并还原被篡改的治理文件；返回被篡改的相对路径列表。"""
    snap_dir = os.path.join(config.state_dir(pid, "integrity"), run_id)
    tampered = []
    for rel, digest in hashes.items():
        full = util.p(rel)
        cur = None
        if os.path.exists(full):
            with open(full, "rb") as fh:
                cur = hashlib.sha256(fh.read()).hexdigest()
        if cur != digest:
            tampered.append(rel)
            shutil.copy2(os.path.join(snap_dir, rel), full)
    return tampered


def execute(proj, task: dict, order_path: str, dry_run: bool = False) -> dict:
    """在 worktree 里执行一张卡；返回 {status, branch, worktree, base, commit, note}。

    status: ok / nochange / denied / error
    """
    config.assert_repo(proj)
    if not _tracked_clean(proj.repo):
        return {"status": "error",
                "note": "主工作区有未提交改动，自动闭环拒绝开工（先人工提交/stash）"}
    base = util.head_sha(proj.repo)
    if not base:
        return {"status": "error", "note": "仓库没有提交历史"}
    run_id = f"{task['id']}-{int(time.time())}"
    branch = f"agentops/{run_id}"
    worktree = os.path.join(config.state_dir(proj.id, "worktrees"), run_id)
    hashes = snapshot_integrity(proj.id, run_id)
    util.git(proj.repo, "worktree", "add", "-b", branch, worktree, base)
    try:
        if dry_run:
            for op in task.get("script") or []:
                full = os.path.join(worktree, op["path"])
                if op["op"] == "write":
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    with open(full, "w", encoding="utf-8") as fh:
                        fh.write(op.get("content", ""))
                elif op["op"] == "delete":
                    os.remove(full)
            agent_note = "dry-run 假执行器（script 操作序列）"
        else:
            if not proj.agent_cmd:
                # worktree/分支已在上面创建：error 也必须带回回收句柄，
                # 否则 loop.cleanup 无从回收 → 每轮泄漏一份 worktree+分支。
                return {"status": "error", "note": "项目未配置 agent_cmd",
                        "branch": branch, "worktree": worktree, "base": base}
            prompt = util.read_text(order_path)
            lane = str(task.get("lane") or "local")
            if lane == "complex":
                # R1：批量文件操作的卡必须由人工/上游标 lane: complex。这里绝不静默退回
                # 本地档——本地 9B 承接批量操作的既往结果是删 675 个源文件。
                if not proj.complex_agent_cmd:
                    return {
                        "status": "error",
                        "note": f"{task['id']}: 项目未配置 complex_agent_cmd，"
                                f"complex 卡拒绝在本地档执行（配置入口见 projects.yaml）",
                        "branch": branch, "worktree": worktree, "base": base}
                template = proj.complex_agent_cmd
            else:
                template = proj.agent_cmd
            cmd = [part.replace("{prompt}", prompt) for part in template]
            # B：按 lane 分档超时——本地 9B 卡用短超时快重排卡死的本地卡（不占住
            # 队头阻塞其他卡）；complex/云档保留项目长超时。未配 local_agent_timeout 时回退。
            run_timeout = (proj.agent_timeout if lane == "complex"
                           else (proj.local_agent_timeout or proj.agent_timeout))
            # Hermes 写保护默认根是 ~/.hermes，会把 worktree 写入全部拒绝；
            # 将安全根钉在隔离 worktree 内：既能落盘，又天然限制越界写。
            result = util.run_cmd(cmd, cwd=worktree, timeout=run_timeout,
                                  env={"HERMES_WRITE_SAFE_ROOT": worktree})
            # 落盘 agent 输出，供复盘与教训蒸馏（此前只记 exit code，排障盲点）
            log_path = os.path.join(config.state_dir(proj.id, "orders"),
                                    f"{run_id}.agent.log")
            try:
                with open(log_path, "w", encoding="utf-8") as fh:
                    fh.write(f"# cmd: {template}\n# lane: {lane} timeout={run_timeout}s\n"
                             f"# exit: {result['exit']}\n")
                    fh.write("## stdout\n" + result["stdout"] + "\n")
                    fh.write("## stderr\n" + result["stderr"] + "\n")
            except OSError:
                pass
            agent_note = f"lane={lane} agent exit={result['exit']}"
            if result["exit"] != 0:
                # 瞬时/真实失败（含超时 exit=124）都发生在 worktree 已建之后：
                # 必须带回 branch/worktree/base，供 loop 重排或 block 后 cleanup 回收。
                return {"status": "error",
                        "note": f"{agent_note}: {result['stderr'][-500:]}",
                        "branch": branch, "worktree": worktree, "base": base}

        tampered = verify_integrity(proj.id, run_id, hashes)
        if tampered:
            return {"status": "denied",
                    "note": f"治理文件被篡改已还原: {tampered}",
                    "branch": branch, "worktree": worktree, "base": base}

        # worktree 里还没 commit，用 status 看改动
        import subprocess
        proc = subprocess.run(["git", "-C", worktree, "-c",
                              "core.quotepath=false", "status", "--porcelain"],
                              capture_output=True, text=True)
        changed = [line[3:].strip() for line in proc.stdout.splitlines()
                   if line.strip()]
        if not changed:
            return {"status": "nochange", "note": agent_note,
                    "branch": branch, "worktree": worktree, "base": base}
        allowed = task.get("allowed_paths") or []
        out_of_scope = [p for p in changed
                        if not any(fnmatch.fnmatch(p, pat) for pat in allowed)]
        if out_of_scope:
            return {"status": "denied",
                    "note": f"超出卡允许路径: {out_of_scope}（允许: {allowed}）",
                    "branch": branch, "worktree": worktree, "base": base}
        util.git(worktree, "config", "user.name", "agentops-loop")
        util.git(worktree, "config", "user.email", "agentops-loop@local")
        util.git(worktree, "add", "-A")
        msg = (f"agentops({task['id']}): {task['objective']}\n\n"
               f"Task: {task['id']}\n")
        util.git(worktree, "commit", "-q", "-m", msg)
        commit = util.head_sha(worktree)
        return {"status": "ok", "branch": branch, "worktree": worktree,
                "base": base, "commit": commit, "note": agent_note}
    finally:
        # denied/error 且已建分支的场景由调用方 cleanup；这里不自动删，
        # 保留现场便于复盘（state 目录有轮转清理）。
        pass


def cleanup(proj, branch: str | None, worktree: str | None,
            keep_branch: bool = False) -> None:
    if worktree and os.path.isdir(worktree):
        util.git(proj.repo, "worktree", "remove", "--force", worktree,
                 check=False)
    if branch and not keep_branch:
        util.git(proj.repo, "branch", "-D", branch, check=False)