"""backlog schema 多战线适配：卡 ID 前缀必须项目无关（AG- 硬编码曾误杀 YY/XD 台账）。"""
import os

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


# ------------------------------------------- human 卡的 approval 不许是占位串
#
# 已入库台账里 human 卡的 approval 实际写作 `none` / `pending_reviewer_and_human`
# （XD-04 / YY-02，2026-11-05 实测）。而 `validate()` 的人签字判据是
# `not approval.strip()` —— 占位串非空，于是「机器给自己发了张空批文」这条路是通的：
# 谁都能把 human 卡 `--set XD-04:in_progress` 推出去，校验一声不响。
# 判据应当是「有没有真锚点」，不是「有没有写字」。

def test_human_card_placeholder_approval_cannot_start_work():
    data = _backlog(["AG-93"])
    data["tasks"][0].update(risk_level="human", status="in_progress", approval="none")
    with pytest.raises(ValueError, match="signoff"):
        plan.validate(data)
    data["tasks"][0]["status"] = "review"
    with pytest.raises(ValueError, match="signoff"):
        plan.validate(data)


def test_human_card_with_real_signoff_anchor_passes():
    """反例：带 signoff 锚点放行，免得修法退化成「human 卡一律不许开工」。"""
    data = _backlog(["AG-94"])
    data["tasks"][0].update(risk_level="human", status="in_progress",
                            approval="signoff 2026-11-05 用户会话批准：只动文档，不碰门禁")
    assert plan.validate(data)


def test_queued_human_card_may_await_signature():
    """backlog/planned 的 human 卡还没有签字是正常状态，不许判红——
    否则台账连「登记一张待审批的卡」都做不到。"""
    for st in ("backlog", "planned"):
        data = _backlog(["AG-95"])
        data["tasks"][0].update(risk_level="human", status=st, approval="none")
        assert plan.validate(data)


def test_set_status_rejects_transition_that_breaks_the_contract(tmp_path):
    """`--set` 是文本直改 status 行，改完必须回读校验后再落地。

    少了这一道，把 human 卡推到 in_progress 当场不报错，却留下一份非法台账——
    下一个读者（tick / 中枢）在 load() 处硬失败，等于把一次误操作放大成整条链路停摆。
    """
    import json

    path = str(tmp_path / "backlog.yaml")
    task = _task("AG-96")
    task.update(risk_level="human", status="planned", approval="none")
    lines = ["# 边界注释不许被 --set 抹掉\n", 'version: "1.0"\n',
             'updated: "2026-11-05"\n', "scope: demo\n", "tasks:\n"]
    for i, (k, v) in enumerate(task.items()):
        if isinstance(v, list):
            body = "[" + ", ".join(json.dumps(x, ensure_ascii=False) for x in v) + "]"
        elif isinstance(v, str):
            body = v
        else:
            body = json.dumps(v)
        lines.append(f"{'  - ' if i == 0 else '    '}{k}: {body}\n")
    with open(path, "w", encoding="utf-8") as fh:
        fh.writelines(lines)

    with pytest.raises(ValueError, match="signoff"):
        plan.set_status(path, "AG-96", "in_progress")
    text = open(path, encoding="utf-8").read()
    assert "status: planned" in text          # 拒绝即回滚，不写脏台账
    assert "in_progress" not in text
    assert not os.path.exists(path + ".tmp")   # 失败连临时文件都不该留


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


# --------------------------------------- 顶格键重复（HC-32 事故的机判化）

def test_duplicate_root_tasks_key_raises(tmp_path):
    """yaml.dump 整份文档拼在尾部 = 多一个顶格 `tasks:` ⇒ 后者静默遮蔽前者。

    2026-11-05 真实发生过：28 张卡的台账当场「只剩 2 张」，且 PyYAML 不报错。
    """
    import yaml
    path = tmp_path / "backlog.yaml"
    good = yaml.safe_dump(_backlog(["AG-01", "AG-02"]), allow_unicode=True)
    shadow = yaml.safe_dump(_backlog(["AG-99"]), allow_unicode=True)
    path.write_text(good + shadow, encoding="utf-8")
    assert len(yaml.safe_load(path.read_text(encoding="utf-8"))["tasks"]) == 1  # 遮蔽真实存在
    with pytest.raises(ValueError, match="顶格键重复"):
        plan.load(str(path))


def test_live_legion_backlog_has_one_tasks_key():
    """真台账只允许一个顶格 `tasks:`，且顶格键不重复。"""
    legion = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "agentops", "loop", "legion-backlog.yaml")
    if not os.path.isfile(legion):
        pytest.skip("legion-backlog.yaml 不在盘上")
    assert plan._duplicate_root_keys(legion) == []
    data = plan.load(legion)
    ids = [t["id"] for t in data["tasks"]]
    assert len(ids) == len(set(ids))
