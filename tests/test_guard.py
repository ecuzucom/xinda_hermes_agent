"""守卫单元测试：分级 / 测试放宽 / trailer / 内容红线。"""
import os

from agentops_hub import guard, util


def _policy():
    return guard.load_policy(util.p("policies", "demo.yaml"))


def test_classify_tiers():
    policy = _policy()
    assert guard.classify("doc/a.md", policy)[0] == "auto"
    assert guard.classify("scripts/x.py", policy)[0] == "confirm"
    assert guard.classify("src/rosclaw/src/safety_validator.cpp",
                          policy)[0] == "human"
    assert guard.classify("docker/compose.yml", policy)[0] == "human"
    # 未登记路径默认 confirm（宁可多一次评审）
    assert guard.classify("unknown/dir/file.txt", policy)[0] == "confirm"


def test_test_weakening():
    base = "def test_a():\n    assert 1\n    assert 2\n"
    assert guard.test_weakening(base, "def test_a():\n    assert 1\n")
    assert guard.test_weakening(base, "")
    assert guard.test_weakening(
        base, base + "\nimport pytest\n@pytest.mark.skip\ndef test_b():\n    assert 3\n")
    assert not guard.test_weakening(base, base)
    assert not guard.test_weakening(None, "whatever")


def test_parse_trailers():
    msg = ("fix: x\n\nApproved-by: zhang\nEvidence: doc/a.md, tests/t.py\n"
           "Approved-by: ignored-second\n")
    t = guard.parse_trailers(msg)
    assert t["Approved-by"] == "zhang"
    assert t["Evidence"] == "doc/a.md, tests/t.py"


def test_redline_speed_raise(tmp_path):
    policy = _policy()
    f = tmp_path / "safety_config.yaml"
    f.write_text("max_linear_speed: 3.0\n", encoding="utf-8")
    v = guard.scan_redlines(str(tmp_path), ["safety_config.yaml"], policy)
    assert v and v[0]["rule"] == "safety-threshold-raise"
    f.write_text("max_linear_speed: 0.3\n", encoding="utf-8")
    assert not guard.scan_redlines(str(tmp_path), ["safety_config.yaml"], policy)