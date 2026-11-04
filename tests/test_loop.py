"""闭环集成测试：dry-run 全链路 / 发布回滚演练 / 治理完整性 / 越权拒绝。

全部在临时 git 仓库里跑，不碰真实项目、不需要 GPU/网络。
"""
import os

from agentops_hub import executor, lessons, loop, plan, release, runs, util


def test_dryrun_full_cycle(proj, repo):
    head_before = util.head_sha(str(repo))
    summary = loop.run_project(proj, dry_run=True, use_llm=False)
    assert summary["cards"][0]["status"] == "ok(dry-run)"
    # 主分支一个字节没动，worktree 已清理
    assert util.head_sha(str(repo)) == head_before
    assert not (repo / "doc" / "note.md").exists()
    rows = runs.read_runs("demo")
    assert rows and rows[0]["dry_run"] is True
    # dry-run 不推进卡状态（真执行时仍可重跑）
    data = plan.load(util.p(proj.backlog))
    assert data["tasks"][0]["status"] == "backlog"


def test_publish_success(proj, repo):
    data = plan.load(util.p(proj.backlog))
    task = data["tasks"][0]
    order = plan.write_order(task, util.STATE)
    res = executor.execute(proj, task, order, dry_run=True)
    assert res["status"] == "ok"
    pub = release.publish(proj, res["branch"], res["base"])
    assert pub["status"] == "ok"
    assert (repo / "doc" / "note.md").exists()
    executor.cleanup(proj, res["branch"], res["worktree"])


def test_publish_rollback_restores_repo_and_config(proj, repo, tmp_path,
                                                   monkeypatch):
    # 健康检查必红 → 触发回滚；配置文件先被"改坏"再应还原
    cfg = tmp_path / "runtime.json"
    cfg.write_text('{"ok": true}', encoding="utf-8")
    proj.health = ["false"]
    proj.reload = ["true"]
    proj.snapshots = [str(cfg)]
    monkeypatch.setattr(release.time, "sleep", lambda s: None)

    data = plan.load(util.p(proj.backlog))
    task = data["tasks"][0]
    order = plan.write_order(task, util.STATE)
    res = executor.execute(proj, task, order, dry_run=True)
    assert res["status"] == "ok"
    pub = release.publish(proj, res["branch"], res["base"])
    assert pub["status"] == "rolled_back"
    # 合并的文档被 revert 掉，历史保留（不是 reset --hard）
    assert not (repo / "doc" / "note.md").exists()
    log = util.git(str(repo), "log", "--oneline")
    assert "rollback" in log and "agentops" in log
    assert cfg.read_text(encoding="utf-8") == '{"ok": true}'
    executor.cleanup(proj, res["branch"], res["worktree"])


def test_out_of_scope_denied(proj, repo):
    data = plan.load(util.p(proj.backlog))
    task = data["tasks"][0]
    task["script"] = [{"op": "write", "path": "scripts/evil.py",
                       "content": "x = 1\n"}]
    order = plan.write_order(task, util.STATE)
    res = executor.execute(proj, task, order, dry_run=True)
    assert res["status"] == "denied"
    assert "超出卡允许路径" in res["note"]
    assert not (repo / "scripts" / "evil.py").exists()
    executor.cleanup(proj, res.get("branch"), res.get("worktree"))


def test_guard_denies_human_path(proj, repo):
    data = plan.load(util.p(proj.backlog))
    task = data["tasks"][0]
    task["allowed_paths"] = ["src/**", "doc/**"]
    task["script"] = [{"op": "write",
                       "path": "src/rosclaw/config/safety_config.yaml",
                       "content": "max_linear_speed: 3.0\n"}]
    order = plan.write_order(task, util.STATE)
    res = executor.execute(proj, task, order, dry_run=True)
    assert res["status"] == "ok"  # 执行器只管路径范围，分级由守卫判
    verdict = release.guard_check(proj, res["worktree"], res["base"])
    assert verdict["verdict"] == "deny"
    assert verdict["tier"] == "human"
    executor.cleanup(proj, res["branch"], res["worktree"])


def test_governance_integrity_restore(hub_env):
    hashes = executor.snapshot_integrity("demo", "run1")
    target = util.p("policies", "demo.yaml")
    original = util.read_text(target)
    with open(target, "a", encoding="utf-8") as fh:
        fh.write("\n# tampered\n")
    tampered = executor.verify_integrity("demo", "run1", hashes)
    assert "policies/demo.yaml" in tampered
    assert util.read_text(target) == original


def test_failed_run_becomes_candidate(proj, repo):
    runs.record_run("demo", "T-X", "failed", note="pytest 红",
                    gates=[{"cmd": "pytest", "exit": 1, "stderr": "boom"}])
    from agentops_hub import extract
    facts = extract.collect(proj)
    added = extract.distill(proj, facts, use_llm=False)
    assert added == 1
    pending = lessons.pending_candidates("demo")
    assert "T-X" in pending[0]["symptom"]


def test_complex_lane_uses_external_cmd(proj, repo, monkeypatch):
    """卡标 lane: complex → 起外派档；本地档一个字节都不该被 spawn。"""
    proj.agent_cmd = ["hermes", "-z", "{prompt}", "--cli"]
    proj.complex_agent_cmd = ["/bin/echo", "--timeout", "1500", "--", "{prompt}"]
    seen = {}

    def fake_run_cmd(cmd, **kw):
        seen["cmd"] = cmd
        seen["cwd"] = kw.get("cwd")
        return {"exit": 0, "stdout": "", "stderr": ""}

    monkeypatch.setattr(util, "run_cmd", fake_run_cmd)
    data = plan.load(util.p(proj.backlog))
    task = data["tasks"][0]
    task["lane"] = "complex"
    order = plan.write_order(task, util.STATE)
    res = executor.execute(proj, task, order, dry_run=False)
    assert seen["cmd"][0] == "/bin/echo", seen
    assert "hermes" not in seen["cmd"], "复杂卡静默退回本地档"
    assert res["status"] == "nochange" and "lane=complex" in res["note"]
    executor.cleanup(proj, res.get("branch"), res.get("worktree"))


def test_complex_lane_refuses_silent_downgrade(proj, repo, monkeypatch):
    """没配 complex_agent_cmd 的项目接到 complex 卡必须拒跑，而不是用 9B 硬扛。"""
    proj.agent_cmd = ["hermes", "-z", "{prompt}", "--cli"]
    proj.complex_agent_cmd = []
    called = []
    monkeypatch.setattr(util, "run_cmd",
                        lambda *a, **k: called.append(a) or
                        {"exit": 0, "stdout": "", "stderr": ""})
    data = plan.load(util.p(proj.backlog))
    task = data["tasks"][0]
    task["lane"] = "complex"
    order = plan.write_order(task, util.STATE)
    res = executor.execute(proj, task, order, dry_run=False)
    assert res["status"] == "error" and "complex_agent_cmd" in res["note"]
    assert called == [], "拒跑路径里不能 spawn 任何 agent"
    executor.cleanup(proj, res.get("branch"), res.get("worktree"))


# ---------------------------------------------------------------------------
# 治本：瞬时故障重排（不再一次抖动就永久 blocked）
# ---------------------------------------------------------------------------
def _fake_agent_result(note):
    return {"status": "error", "note": note,
            "branch": None, "worktree": None, "base": "cafebabe"}


def test_is_transient_marker_coverage():
    assert loop._is_transient(_fake_agent_result("lane=local agent exit=124 timed out"))
    assert loop._is_transient(_fake_agent_result("HTTP 429 rate limit"))
    assert loop._is_transient(_fake_agent_result("connection refused 11434"))
    assert not loop._is_transient(_fake_agent_result("lane=local agent exit=1 compile error"))
    assert not loop._is_transient(_fake_agent_result("超出卡允许路径"))


def test_plan_requeue_transient_unit(hub_env):
    backlog = hub_env / "projects" / "demo" / "backlog.yaml"
    card = {
        "id": "T-RT", "objective": "重排单元测试卡目标", "status": "in_progress",
        "risk_level": "auto", "owner": "t", "approval": "auto", "priority": 5,
        "depends_on": [], "inputs": ["x"], "constraints": ["y"],
        "acceptance": ["z"], "evidence": ["z"], "allowed_paths": ["doc/**"],
    }
    util.dump_yaml(str(backlog), {"version": "1.0", "project": "demo",
                                  "tasks": [card]})
    p = str(backlog)
    assert plan.retry_count(p, "T-RT") == 0
    assert plan.requeue_transient(p, "T-RT", "timeout") == "retry"
    assert plan.retry_count(p, "T-RT") == 1
    assert plan.load(p)["tasks"][0]["status"] == "planned"
    # 模拟下一 tick：loop 会把 planned 重新拉回 in_progress 再执行
    plan.set_status(p, "T-RT", "in_progress")
    assert plan.requeue_transient(p, "T-RT", "timeout") == "retry"   # ->2
    assert plan.retry_count(p, "T-RT") == plan.MAX_RETRY
    plan.set_status(p, "T-RT", "in_progress")
    assert plan.requeue_transient(p, "T-RT", "timeout") == "exhausted"
    assert plan.retry_count(p, "T-RT") == plan.MAX_RETRY  # 不再增长


def test_transient_error_requeues_then_blocks(proj, repo, monkeypatch):
    """同一张卡连续三次超时：前两次回 planned 重试，第三次才 blocked。"""
    monkeypatch.setattr(executor, "execute",
                        lambda *a, **k: _fake_agent_result("lane=local agent exit=124 timed out"))
    monkeypatch.setattr(executor, "cleanup", lambda *a, **k: None)
    p = util.p(proj.backlog)

    loop.run_project(proj, dry_run=False, max_cards=1, use_llm=False)
    t = plan.load(p)["tasks"][0]
    assert t["status"] == "planned" and t.get("retry_count") == 1, t
    assert [r["outcome"] for r in runs.read_runs("demo")] == ["retry"]

    loop.run_project(proj, dry_run=False, max_cards=1, use_llm=False)
    t = plan.load(p)["tasks"][0]
    assert t["status"] == "planned" and t.get("retry_count") == 2, t

    loop.run_project(proj, dry_run=False, max_cards=1, use_llm=False)
    t = plan.load(p)["tasks"][0]
    assert t["status"] == "blocked" and t.get("retry_count") == 2, t
    outs = [r["outcome"] for r in runs.read_runs("demo")]
    assert outs == ["retry", "retry", "failed"], outs


def test_real_failure_blocks_immediately(proj, repo, monkeypatch):
    """非瞬时错误（真实越权/编译失败）不重试，第一轮直接 blocked。"""
    monkeypatch.setattr(executor, "execute",
                        lambda *a, **k: _fake_agent_result("lane=local agent exit=1 compile error"))
    monkeypatch.setattr(executor, "cleanup", lambda *a, **k: None)
    loop.run_project(proj, dry_run=False, max_cards=1, use_llm=False)
    t = plan.load(util.p(proj.backlog))["tasks"][0]
    assert t["status"] == "blocked" and t.get("retry_count") is None, t
    assert [r["outcome"] for r in runs.read_runs("demo")] == ["failed"]


def test_retry_outcome_neutralizes_first_pass_metric():
    """retry 记录不计入一次通过率分母：重试后成功仍算 first-pass ok。"""
    rows = [
        {"task": "T-A", "outcome": "retry", "dry_run": False},
        {"task": "T-A", "outcome": "ok", "dry_run": False},
    ]
    m = runs.metrics(rows)
    assert m["runs"] == 1 and m["first_pass_rate"] == 1.0, m


def test_lane_aware_timeout(proj, repo, monkeypatch):
    """B：本地档用 local_agent_timeout 短超时，complex 档用 agent_timeout 长超时。"""
    proj.agent_cmd = ["hermes", "-z", "{prompt}"]
    proj.complex_agent_cmd = ["qoder-complex-task", "{prompt}"]
    proj.local_agent_timeout = 420
    proj.agent_timeout = 1800
    seen = []
    monkeypatch.setattr(util, "run_cmd",
                        lambda cmd, **kw: seen.append(kw.get("timeout")) or
                        {"exit": 0, "stdout": "", "stderr": ""})

    data = plan.load(util.p(proj.backlog))
    local_task = data["tasks"][0]                      # 无 lane 字段 → local
    local_task["id"] = "T-LOC"                          # 错开 run_id（同秒会撞分支名）
    order = plan.write_order(local_task, util.STATE)
    res = executor.execute(proj, local_task, order, dry_run=False)
    assert res["status"] == "nochange"
    assert seen[-1] == 420, "本地档必须用 local_agent_timeout"
    executor.cleanup(proj, res.get("branch"), res.get("worktree"))

    data = plan.load(util.p(proj.backlog))
    cx_task = data["tasks"][0]
    cx_task["id"] = "T-CX"
    cx_task["lane"] = "complex"
    order = plan.write_order(cx_task, util.STATE)
    res = executor.execute(proj, cx_task, order, dry_run=False)
    assert seen[-1] == 1800, "complex 档必须用 agent_timeout"
    executor.cleanup(proj, res.get("branch"), res.get("worktree"))


def test_local_timeout_falls_back_when_unset(proj, repo, monkeypatch):
    """未配 local_agent_timeout（=0）时本地档回退到 agent_timeout，行为向后兼容。"""
    proj.agent_cmd = ["hermes", "-z", "{prompt}"]
    proj.local_agent_timeout = 0
    proj.agent_timeout = 1800
    seen = []
    monkeypatch.setattr(util, "run_cmd",
                        lambda cmd, **kw: seen.append(kw.get("timeout")) or
                        {"exit": 0, "stdout": "", "stderr": ""})
    data = plan.load(util.p(proj.backlog))
    task = data["tasks"][0]
    order = plan.write_order(task, util.STATE)
    res = executor.execute(proj, task, order, dry_run=False)
    assert seen[-1] == 1800
    executor.cleanup(proj, res.get("branch"), res.get("worktree"))


def test_error_paths_carry_cleanup_handles(proj, repo):
    """活验中抓到的回归：worktree 建好后的 error/nochange/denied 都必须带回
    branch/worktree/base，否则 loop.cleanup 无从回收 → 每轮泄漏一份（真实
    克隆上连续 3 轮超时=3 份残留 agentops/* 分支）。用真实非零退出的 agent 跑。
    """
    import subprocess
    proj.agent_cmd = ["/bin/false"]                # 非零退出 → 命中 error 分支
    data = plan.load(util.p(proj.backlog))
    task = data["tasks"][0]
    task["id"] = "T-LEAK"
    order = plan.write_order(task, util.STATE)
    res = executor.execute(proj, task, order, dry_run=False)
    assert res["status"] == "error", res
    for k in ("branch", "worktree", "base"):
        assert res.get(k), f"error 返回缺 {k}，cleanup 无法回收→泄漏"
    assert os.path.isdir(res["worktree"])          # 此刻 worktree 确实存在
    executor.cleanup(proj, res["branch"], res["worktree"])
    assert not os.path.isdir(res["worktree"])      # 回收后目录消失
    listed = subprocess.run(
        ["git", "-C", str(repo), "branch", "--list", res["branch"]],
        capture_output=True, text=True).stdout
    assert res["branch"] not in listed              # 分支也已删除
