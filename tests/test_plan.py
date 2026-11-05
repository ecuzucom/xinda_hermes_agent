"""任务卡状态机：选卡顺序 / 状态推进 / blocked 必须带 note / 工单字段。"""
import pytest

from agentops_hub import loop, plan, util


def _backlog(tmp_path, tasks):
    path = tmp_path / "backlog.yaml"
    util.dump_yaml(str(path), {"version": "1.0", "tasks": tasks})
    return str(path)


def _task(tid, risk="auto", priority=5, status="backlog", deps=None):
    return {"id": tid, "objective": f"目标 {tid} 足够长", "status": status,
            "risk_level": risk, "owner": "t", "approval": "auto",
            "priority": priority, "depends_on": deps or [],
            "inputs": ["i"], "constraints": ["c"], "acceptance": ["a"],
            "evidence": ["e"], "allowed_paths": ["doc/**"]}


def test_select_order_risk_then_priority(hub_env, tmp_path):
    tasks = [_task("T-H", risk="human", priority=9),
             _task("T-C", risk="confirm", priority=9),
             _task("T-A1", priority=1), _task("T-A2", priority=7)]
    tasks[0]["approval"] = "zhang signoff"
    data = plan.load(_backlog(tmp_path, tasks))
    assert plan.select_next(data)["id"] == "T-A2"
    # 默认上限 confirm：human 卡即使优先级最高也不选（机器没有签字资格）；
    # 风险升序是第一关键字，只有没有 auto/confirm 候选时 human 才可能被选。
    only_human = plan.load(_backlog(tmp_path, tasks[:1]))
    assert plan.select_next(only_human) is None
    assert plan.select_next(only_human, max_risk="human")["id"] == "T-H"


def test_dependency_gate(hub_env, tmp_path):
    tasks = [_task("T-A"), _task("T-B", priority=9, deps=["T-A"])]
    data = plan.load(_backlog(tmp_path, tasks))
    assert plan.select_next(data)["id"] == "T-A"


def test_status_transitions_and_note(hub_env, tmp_path):
    path = _backlog(tmp_path, [_task("T-A")])
    assert plan.set_status(path, "T-A", "planned") == ("backlog", "planned")
    assert plan.set_status(path, "T-A", "in_progress")[1] == "in_progress"
    with pytest.raises(ValueError):
        plan.set_status(path, "T-A", "done")  # 必须经 review
    with pytest.raises(ValueError):
        plan.set_status(path, "T-A", "blocked")  # 缺 note
    plan.set_status(path, "T-A", "blocked", note="门禁红")
    plan.set_status(path, "T-A", "backlog", note="修复后重排")
    # 注释保留：只改 status 行
    assert "objective" in util.read_text(path)


def test_work_order_requires_fields(hub_env):
    task = _task("T-A")
    assert "T-A" in plan.work_order(task)
    task["acceptance"] = []
    with pytest.raises(ValueError):
        plan.work_order(task)


def test_cycle_rejected(hub_env, tmp_path):
    tasks = [_task("T-A", deps=["T-B"]), _task("T-B", deps=["T-A"])]
    with pytest.raises(ValueError, match="成环"):
        plan.load(_backlog(tmp_path, tasks))


# --------------------------------------------- v1/v2 文件级方言冲突要能被归因（HC-14）
#
# 三条战线台账都是 v1 文件头（`scope` 必填），喂给 v2 中枢校验时 schema 只会说
# `Additional properties are not allowed ('scope' was unexpected)`——读的人分不出
# 这是「方言撞了」还是「手滑多写一个键」，于是中枢体检对项目台账覆盖率 0/3 长期无人看懂。
# 这里只补**报错口径**，不动 `schemas/backlog.json`（放宽顶层属方言裁定，risk=human）。

def _v1_head(tmp_path, extra="scope"):
    path = tmp_path / "backlog.yaml"
    util.dump_yaml(str(path), {"version": "1.0", extra: "demo-zy",
                               "tasks": [_task("T-A")]})
    return str(path)


def test_v1_scope_rejected_with_dialect_hint(hub_env, tmp_path):
    with pytest.raises(ValueError) as exc:
        plan.load(_v1_head(tmp_path))
    msg = str(exc.value)
    assert "'scope' was unexpected" in msg, msg
    assert "02-card-schema.md" in msg, msg      # 指向口径，不让人猜
    assert "project:" in msg, msg               # 给出改法而不是只报失败


def test_unrelated_unknown_key_has_no_dialect_hint(hub_env, tmp_path):
    """反向断言：提示只认已知的 v1 字段，否则它会变成一条谁都不读的固定后缀。"""
    with pytest.raises(ValueError) as exc:
        plan.load(_v1_head(tmp_path, extra="scop"))
    assert "02-card-schema.md" not in str(exc.value)


def test_check_all_surfaces_dialect_hint(hub_env, repo, capsys):
    """体检行是操作者唯一会读的那一行，归因必须一路带到 `FAIL <pid> backlog` 里。"""
    ledger = hub_env / "agentops" / "loop" / "backlog.yaml"
    ledger.parent.mkdir(parents=True)
    util.dump_yaml(str(ledger), {"version": "1.0", "scope": "demo",
                                 "tasks": [_task("T-A")]})
    util.dump_yaml(util.p("projects.yaml"), {
        "version": "1.0",
        "projects": [{
            "id": "demo",
            "repo": str(repo),
            "policy": "policies/demo.yaml",
            "backlog": "agentops/loop/backlog.yaml",
            "lessons": "projects/demo/lessons.yaml",
        }],
    })
    assert loop.check_all() == 1
    out = capsys.readouterr().out
    assert "FAIL demo backlog" in out, out
    assert "02-card-schema.md" in out, out

# ------------------------------------------- v2 与 v1 同口径：human 卡要真签字
#
# v2 原本只查「approval 非空」，且 done 状态连 signoff 都不要求——占位串（`none`、
# `pending_reviewer_and_human`，2026-11-05 在 XD-04 / YY-02 上实测存在）就能充当
# 「人已批准」。判据应当是锚点在不在，不是字在不在。

def test_human_placeholder_approval_cannot_start_work(hub_env, tmp_path):
    tasks = [_task("T-X", risk="human", status="planned")]
    tasks[0]["approval"] = "none"
    path = _backlog(tmp_path, tasks)
    with pytest.raises(ValueError, match="signoff"):
        plan.set_status(path, "T-X", "in_progress")
    assert "in_progress" not in util.read_text(path)


def test_human_card_with_signoff_starts(hub_env, tmp_path):
    tasks = [_task("T-X", risk="human", status="planned")]
    tasks[0]["approval"] = "signoff 2026-11-05 用户批准：只动 docs"
    path = _backlog(tmp_path, tasks)
    assert plan.set_status(path, "T-X", "in_progress") == ("planned", "in_progress")


def test_human_done_still_needs_signoff(hub_env, tmp_path):
    tasks = [_task("T-X", risk="human", status="review")]
    tasks[0]["approval"] = "pending_reviewer_and_human"
    path = _backlog(tmp_path, tasks)
    with pytest.raises(ValueError, match="signoff"):
        plan.set_status(path, "T-X", "done", note="收口")
