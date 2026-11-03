"""backlog schema 多战线适配：卡 ID 前缀必须项目无关（AG- 硬编码曾误杀 YY/XD 台账）。"""
import pytest

from agentops.loop import plan


def _task(tid):
    return {"id": tid, "objective": f"目标 {tid} 描述足够长", "status": "backlog",
            "risk_level": "auto", "owner": "engineer", "approval": "auto",
            "priority": 5, "depends_on": [], "inputs": ["i"],
            "constraints": ["c"], "acceptance": ["a"], "evidence": ["e"],
            "allowed_paths": ["doc/"]}


def _backlog(ids):
    return {"version": "1.0", "scope": "demo", "tasks": [_task(i) for i in ids]}


def test_multi_project_id_prefixes_pass():
    """三线真实形态：AG-15 / YY-01.5（带子序号）/ XD-04 都要过契约。"""
    assert plan.validate(_backlog(["AG-15", "YY-01", "YY-01.5", "XD-04"]))


def test_lowercase_or_loose_id_rejected():
    with pytest.raises(ValueError, match="契约校验失败"):
        plan.validate(_backlog(["yy-1"]))
    with pytest.raises(ValueError, match="契约校验失败"):
        plan.validate(_backlog(["TOO-LONG-PREFIX-01"]))


def test_root_requires_version_and_scope():
    data = _backlog(["AG-01"])
    del data["scope"]
    with pytest.raises(ValueError, match="scope"):
        plan.validate(data)
