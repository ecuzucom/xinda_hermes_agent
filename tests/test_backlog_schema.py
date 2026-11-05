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


# ------------------------------------------- v1 选卡也要有风险上限（与 v2 同一口径）
#
# `scripts/agent_loop_tick.py` 直接把 `select_next()` 的返回值派给 Hermes，而 human 级卡
# 在 guard 处必然 denied——v2 早就为此加了 `max_risk`（"选了也只会在 guard 处 denied，
# 白白烧一轮推理"），v1 漏掉：框架卡库只剩一张 human 卡时，`--next` 照样把它端出去。

def _human_only_backlog():
    data = _backlog(["AG-90"])
    data["tasks"][0].update(risk_level="human",
                            approval="待人类批准锚点（无 signoff 不得开工）")
    return data


def test_human_card_not_selected_by_default():
    data = _human_only_backlog()
    assert plan.select_next(data) is None
    assert plan.select_next(data, max_risk="human")["id"] == "AG-90"


def test_confirm_wins_over_higher_priority_human():
    data = _backlog(["AG-91"])
    data["tasks"][0].update(risk_level="human", priority=99, approval="signoff by zhang")
    data["tasks"].append(_task("AG-92"))
    data["tasks"][-1]["priority"] = 1
    assert plan.select_next(data)["id"] == "AG-92"


def test_next_names_pending_human_cards(tmp_path, monkeypatch, capsys):
    """没有可开工卡时，要说出「有几张在等审批」——否则 NO_TASK 会被读成「活干完了」。"""
    import yaml
    path = tmp_path / "backlog.yaml"
    path.write_text(yaml.safe_dump(_human_only_backlog(), allow_unicode=True),
                    encoding="utf-8")
    assert plan.main(["--file", str(path), "--next"]) == 0
    out = capsys.readouterr().out
    assert "NO_TASK" in out, out
    assert "AG-90" in out and "human" in out, out
