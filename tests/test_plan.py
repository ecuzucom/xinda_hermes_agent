"""任务卡状态机：选卡顺序 / 状态推进 / blocked 必须带 note / 工单字段。"""
import pytest

from agentops_hub import plan, util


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