"""经验蒸馏：JSON 解析容错 / 启发式兜底 / 候选排卡。"""
from agentops_hub import extract, plan, util


def test_parse_json_array_tolerates_noise():
    text = '前置废话\n```json\n[{"symptom": "s", "root_cause": "r", "fix": "f"}]\n```\n'
    parsed = extract._parse_json_array(text)
    assert parsed and parsed[0]["symptom"] == "s"
    assert extract._parse_json_array("没有数组") is None
    assert extract._parse_json_array("") is None


def test_heuristic_from_failures():
    facts = {"telemetry": {}, "failures": [
        {"task": "T-1", "outcome": "failed",
         "gates": [{"cmd": "pytest", "exit": 1, "stderr": "AssertionError"}]},
        {"task": "T-2", "outcome": "denied", "note": "human 级路径"}]}
    cands = extract.heuristic_candidates(facts)
    assert len(cands) == 2
    assert "AssertionError" in cands[0]["root_cause"]


def test_card_from_candidate_appends_and_dedupes(hub_env, proj):
    cand = {"key": "abc123", "symptom": "某症状足够长", "root_cause": "r",
            "fix": "f"}
    card = extract.card_from_candidate(cand)
    backlog = util.p(proj.backlog)
    extract.append_card(backlog, card)
    extract.append_card(backlog, card)  # 重复 id 跳过
    data = plan.load(backlog)
    ids = [t["id"] for t in data["tasks"]]
    assert ids.count(card["id"]) == 1