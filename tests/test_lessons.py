"""教训库：候选去重 / 晋升需用例钉住 / 过期复核。"""
import datetime

import pytest

from agentops_hub import lessons, util


def test_candidate_dedupe(hub_env):
    cand = {"symptom": "网关重启后配置丢失", "root_cause": "未做快照",
            "fix": "重载前备份配置"}
    assert lessons.add_candidate("demo", cand) is True
    assert lessons.add_candidate("demo", dict(cand)) is False
    # 归一化：空白差异视为同一条
    assert lessons.add_candidate(
        "demo", {**cand, "symptom": "网关重启后 配置丢失"}) is False
    assert len(lessons.pending_candidates("demo")) == 1


def test_promote_requires_case_and_marks_done(hub_env, repo):
    cand = {"symptom": "巡检日志坏行导致整份读不出", "root_cause": "json 解析未容错",
            "fix": "坏行跳过并计数", "scope": "logs"}
    lessons.add_candidate("demo", cand)
    key = lessons.candidate_key(cand["symptom"])
    case = "tests/test_badline.py"
    (repo / "tests").mkdir()
    (repo / case).write_text("def test_badline():\n    assert True\n",
                             encoding="utf-8")
    lessons_file = util.p("projects", "demo", "lessons.yaml")
    util.dump_yaml(lessons_file, {"version": "1.0", "lessons": []})
    lid = lessons.promote("demo", lessons_file, key, case=case, evidence=case)
    assert lid == "L-001"
    data = lessons.load(lessons_file)
    assert len(data["lessons"]) == 1
    assert lessons.check(data, str(repo)) == []
    # 晋升后不再出现在待办候选里
    assert lessons.pending_candidates("demo") == []


def test_expired_lesson_fails_check(hub_env, repo):
    data = {"version": "1.0", "lessons": [{
        "id": "L-001", "symptom": "旧结论足够长", "root_cause": "根因足够长",
        "fix": "修法足够长", "evidence_path": "README.md", "case": "README.md",
        "commit": "HEAD", "expires_at": "2020-01-01", "scope": "doc",
        "status": "active"}]}
    problems = lessons.check(data, str(repo), today=datetime.date(2026, 10, 30))
    assert any("过期" in p for p in problems)