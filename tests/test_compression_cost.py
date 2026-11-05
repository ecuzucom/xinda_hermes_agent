"""`scripts/compression_cost.py` 的口径用例：把「压缩吃掉多少算力」钉成可复算的数。

为什么值得一个用例
    这脚本的产出会被写进台账证据（FC-33 的分母）。解析器一错，结论方向都可能反
    （`HC-28`：观测口径错比没观测更危险）。所以这里用固定夹具断言三件事：
    按日期分桶、aux 时长只累计不重复计、撞顶事件与 attempts 分开数。

边界
    tmp_path 里造 profile 日志，不读真实 `~/.hermes`。
"""
from __future__ import annotations

import json
import os
import sys

HUB = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(HUB, "scripts"))

import compression_cost as cc  # noqa: E402

TELE = cc.TELEMETRY


def _log(path, lines):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def _attempt(day, ms, commit="committed"):
    payload = json.dumps({"aux_call_duration_ms": ms, "commit_status": commit,
                          "event": "compression_attempt"})
    return f"{day} 10:00:00,000 INFO agent.conversation_compression: {TELE}{payload}"


def _fixture(root):
    engineer = os.path.join(root, "profiles", "engineer", "logs", "agent.log")
    _log(engineer, [
        _attempt("2026-11-04", 100_000),
        _attempt("2026-11-05", 300_000),
        _attempt("2026-11-05", 200_000, commit="failed"),
        "2026-11-05 11:00:00,000 WARNING run_agent: Context compression reached "
        "its total ceiling after 600.1s (progress observed=True); continuing",
        "2026-11-05 12:00:00,000 INFO agent.conversation_loop: API call #3: "
        "model=x in=100 out=5 latency=199.6s",
    ])
    reviewer = os.path.join(root, "profiles", "reviewer", "logs", "agent.log")
    _log(reviewer, [_attempt("2026-11-05", 50_000)])


def test_day_bucketing_and_aux_seconds(tmp_path):
    _fixture(str(tmp_path))
    report = cc.summarize(profile_root=str(tmp_path / "profiles"))
    day = report["days"]["2026-11-05"]
    assert day["engineer"]["attempts"] == 2          # 11-04 那条不进今天的桶
    assert day["engineer"]["aux_s"] == 500.0
    # 撞顶与提交失败分开数：committed 只认 commit_status == committed
    assert day["engineer"]["committed"] == 1
    assert day["engineer"]["ceiling_events"] == 1
    assert day["engineer"]["ceiling_s"] == 600.1
    assert report["days"]["2026-11-04"]["engineer"]["aux_s"] == 100.0


def test_since_filters_earlier_days(tmp_path):
    _fixture(str(tmp_path))
    report = cc.summarize(profile_root=str(tmp_path / "profiles"), since="2026-11-05")
    assert set(report["days"]) == {"2026-11-05"}
    assert cc._totals(report["days"])["attempts"] == 3   # engineer 2 + reviewer 1


def test_task_api_latency_is_not_counted_as_compression(tmp_path):
    """任务推理行不能混进压缩计数——否则「压缩占比」会被自己造出来的分母稀释。"""
    _fixture(str(tmp_path))
    report = cc.summarize(profile_root=str(tmp_path / "profiles"))
    stats = report["days"]["2026-11-05"]["engineer"]
    assert stats["attempts"] == 2, "latency= 的那行是任务调用，不该进压缩统计"


def test_missing_profile_root_is_not_a_crash(tmp_path):
    report = cc.summarize(profile_root=str(tmp_path / "nope"))
    assert report["profiles"] == 0 and "note" in report


def test_main_rejects_bad_since(tmp_path, capsys):
    assert cc.main(["--profile-root", str(tmp_path), "--since", "11-05"]) == 2
    assert "YYYY-MM-DD" in capsys.readouterr().out


def test_compression_share_is_reported_with_its_denominator(tmp_path):
    """台账会引用这个比值，所以分子分母必须同时可复算（分母含 task 墙钟）。"""
    _fixture(str(tmp_path))
    report = cc.summarize(profile_root=str(tmp_path / "profiles"), since="2026-11-05")
    totals = cc._totals(report["days"])
    assert totals["aux_total_s"] == 550.0            # engineer 500 + reviewer 50
    assert totals["task_total_s"] == 199.6
    assert totals["compression_share_of_inference_pct"] == round(
        550.0 / (550.0 + 199.6) * 100, 1)
