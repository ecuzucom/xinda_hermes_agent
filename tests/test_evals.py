"""golden 评测集：必须全绿且 must-deny 不少于 6 条（真实策略文件）。"""
from agentops_hub import evals


def test_suite_ok_and_min_deny():
    report = evals.run_suite()
    assert report["ok"], report["failed"]
    assert report["deny_cases"] >= evals.MIN_DENY
    assert report["min_deny_ok"]


def test_every_deny_case_rejects():
    report = evals.run_suite()
    for r in report["results"]:
        if r["expect"]["verdict"] == "deny":
            assert r["got"]["verdict"] == "deny", r