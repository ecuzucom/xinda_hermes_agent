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
