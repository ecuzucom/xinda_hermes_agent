"""oagent 运行时合同测试：九态、每回合统计隔离、总 deadline、提示词画像。

全部离线：不联网、不起 Ollama、不读真实 ~/.oagent（涉及路径的用例把 config
里的路径 monkeypatch 到 tmp_path）。跑法：
cd 工程根 && python3 -m pytest tests/test_oagent_runtime.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from oagent import config, runtime
from oagent.telemetry import Telemetry, TelemetryError


# ── 1. 九态与终态集合 ──────────────────────────────────────────────
def test_task_statuses_are_nine_and_denied_last():
    assert runtime.TASK_STATUSES == (
        "queued", "running", "awaiting_human",
        "success", "failed", "interrupted", "timeout", "quota_limited", "denied",
    )
    assert runtime.TASK_STATUSES[-1] == "denied"
    assert len(runtime.TERMINAL_STATUSES) == 6
    assert set(runtime.TERMINAL_STATUSES) == {
        "success", "failed", "interrupted", "timeout", "quota_limited", "denied",
    }
    # 非终态不得进成功率分母
    non_terminal = set(runtime.TASK_STATUSES) - set(runtime.TERMINAL_STATUSES)
    assert non_terminal == {"queued", "running", "awaiting_human"}


# ── 2. TurnStats：两个 turn 的计数互不共享 ─────────────────────────
def test_turn_stats_snapshots_are_isolated_per_turn():
    s1 = runtime.TurnStats()
    s1.model_req += 3
    s1.in_tok += 100
    s1.tool_calls += 2
    snap1 = s1.snapshot("success", run_id="r1", turn_id="t1")

    s2 = runtime.TurnStats()
    s2.model_req += 1
    snap2 = s2.snapshot("failed", run_id="r1", turn_id="t2", error_type="model_unavailable")

    assert snap1["status"] == "success"
    assert snap1["model_req"] == 3 and snap1["in_tok"] == 100 and snap1["tool_calls"] == 2
    assert snap2["model_req"] == 1 and snap2["in_tok"] == 0
    # 独立快照：第二回合不受第一回合累积影响
    assert snap2["turn_id"] == "t2"
    assert snap2["error_type"] == "model_unavailable"
    assert snap1["turn_id"] == "t1"
    # 显式传入字段覆盖默认，且每个 snapshot 是新 dict（不共享引用）
    assert snap1 is not snap2
    assert snap1["error_type"] is None


def test_turn_stats_snapshot_records_all_counters_and_timing():
    s = runtime.TurnStats()
    s.out_tok = 40
    s.tool_err = 1
    s.human_wait_ms = 12.5
    snap = s.snapshot("denied", started_at=1.0, ended_at=2.0, duration_ms=1000.0,
                      steps=4, task_type="general", prompt_profile="default")
    for key in ("status", "in_tok", "out_tok", "model_req", "model_fail",
                "tool_calls", "tool_err", "human_wait_ms", "started_at", "ended_at",
                "duration_ms", "steps", "task_type", "prompt_profile"):
        assert key in snap, key
    assert snap["out_tok"] == 40 and snap["tool_err"] == 1
    assert snap["human_wait_ms"] == 12.5 and snap["task_type"] == "general"


# ── 3. Deadline：假时钟到期抛 TurnTimeout ──────────────────────────
def test_deadline_check_raises_on_expiry():
    assert runtime.TASK_STATUSES[-1] == "denied"
    assert len(runtime.TERMINAL_STATUSES) == 6
    with pytest.raises(runtime.TurnTimeout):
        runtime.Deadline(10, clock=iter([0, 11]).__next__).check()


def test_deadline_remaining_and_check_within_budget():
    clock = iter([0, 4, 9]).__next__
    dl = runtime.Deadline(10, clock=clock)     # at = 0 + 10 = 10
    assert dl.at == 10
    assert dl.remaining_s() == 6               # 10 - 4
    dl.check()                                 # 9 < 10，不抛
    with pytest.raises(ValueError):
        runtime.Deadline(0, clock=lambda: 0)
    with pytest.raises(ValueError):
        runtime.Deadline(-5, clock=lambda: 0)


# ── 4. 配置：task_timeout / prompt_profiles 默认与覆盖 ─────────────
def test_load_user_config_has_task_timeout_and_profiles_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CONFIG_FILE", str(tmp_path / "config.json"))
    cfg = config.load_user_config()
    assert cfg["task_timeout"] == config.DEFAULT_TASK_TIMEOUT_S
    assert cfg["prompt_profiles"] == {}


def test_load_user_config_task_timeout_override(tmp_path, monkeypatch):
    import json
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(config, "CONFIG_FILE", str(cfg_file))
    cfg_file.write_text(json.dumps({
        "task_timeout": 1800,
        "prompt_profiles": {"reviewer": "只读审查，不改文件。"},
    }), encoding="utf-8")
    cfg = config.load_user_config()
    assert cfg["task_timeout"] == 1800
    assert cfg["prompt_profiles"]["reviewer"] == "只读审查，不改文件。"


def test_prompt_profile_text_default_is_empty_and_named_returns_text():
    profiles = {"strict": "严格模式文本"}
    assert config.prompt_profile_text("default", profiles) == ""
    assert config.prompt_profile_text("general", profiles) == ""
    assert config.prompt_profile_text("strict", profiles) == "严格模式文本"


def test_prompt_profile_text_unknown_hard_fails():
    with pytest.raises(ValueError):
        config.prompt_profile_text("ghost", {"strict": "x"})


# ── 5. 版本化遥测：oagent.events.v1 信封 + 可见写失败 ──────────────
ENVELOPE_KEYS = {"schema_version", "event_id", "ts", "seq", "level", "type",
                 "session_id", "run_id", "data"}


def test_emit_envelope_carries_schema_version_and_ids(tmp_path):
    path = tmp_path / "segments" / "run.jsonl"
    tel = Telemetry(str(path), session_id="sess-1", run_id="run-1")
    rec = tel.emit("turn.started", {"model": "m"}, turn_id="t1")
    tel.close()
    assert rec["schema_version"] == "oagent.events.v1"
    assert rec["session_id"] == "sess-1" and rec["run_id"] == "run-1"
    assert rec["event_id"].startswith("run-1-")
    assert ENVELOPE_KEYS <= set(rec)
    # 每行可独立 json.loads
    lines = path.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event_id"] for line in lines] == [rec["event_id"]]


def test_emit_event_ids_unique_per_event(tmp_path):
    tel = Telemetry(str(tmp_path / "run.jsonl"), run_id="r")
    recs = [tel.emit("t", {}, turn_id="t1") for _ in range(3)]
    idset = {rec["event_id"] for rec in recs}
    assert len(idset) == 3
    tel.close()


def test_emit_caps_single_string_to_4000_chars(tmp_path):
    tel = Telemetry(str(tmp_path / "run.jsonl"))
    rec = tel.emit("tool.requested", {"big": "x" * 9000})
    tel.close()
    assert len(rec["data"]["big"]) <= 4000


def test_emit_still_redacts_secrets_in_envelope_v1(tmp_path):
    secret = "sk-" + "aB3xY9pQ2mZ7vL4k"
    path = tmp_path / "run.jsonl"
    tel = Telemetry(str(path), run_id="r1")
    tel.emit("tool.requested", {"command": f"curl -H 'Authorization: Bearer {secret}'"})
    tel.close()
    blob = path.read_text(encoding="utf-8")
    assert "aB3xY9pQ2mZ7vL4k" not in blob and "[REDACTED" in blob


def test_emit_write_failure_raises_telemetry_error(tmp_path, monkeypatch):
    """写失败不得静默吞掉：必须抛 TelemetryError，不返回成功事件。"""
    tel = Telemetry(str(tmp_path / "run.jsonl"), run_id="r1")

    def _boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(tel._fh, "write", _boom)
    with pytest.raises(TelemetryError):
        tel.emit("turn.finished", {"status": "success"}, turn_id="t1")


def test_emit_flush_failure_raises_telemetry_error(tmp_path, monkeypatch):
    tel = Telemetry(str(tmp_path / "run.jsonl"), run_id="r1")
    monkeypatch.setattr(tel._fh, "flush", lambda *a, **k: (_ for _ in ()).throw(OSError("fs")))
    with pytest.raises(TelemetryError):
        tel.emit("turn.started", {"model": "m"}, turn_id="t1")


# ── 6. 可恢复的上下文压缩：context.json / compactions.jsonl ────────
import hashlib

from oagent import session as session_mod


def _mk_session(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SESSIONS_DIR", str(tmp_path / "sessions"))
    monkeypatch.setattr(config, "LOGS_ROOT", str(tmp_path / "logs" / "sessions"))
    return session_mod.Session.create(str(tmp_path), "m", "ask")


def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_append_updates_transcript_and_active_context(tmp_path, monkeypatch):
    s = _mk_session(tmp_path, monkeypatch)
    s.append_message({"role": "user", "content": "第一步"})
    s.append_message({"role": "assistant", "content": "好的"})
    d = tmp_path / "sessions" / s.sid
    assert len((d / "messages.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    ctx = json.loads((d / "context.json").read_text(encoding="utf-8"))
    assert ctx["version"] == 1 and ctx["session_id"] == s.sid
    assert len(ctx["messages"]) == 2


def test_compression_preserves_transcript_and_records_compaction(tmp_path, monkeypatch):
    s = _mk_session(tmp_path, monkeypatch)
    for i in range(10):
        s.append_message({"role": "user", "content": f"msg{i}"})
    d = tmp_path / "sessions" / s.sid
    transcript = d / "messages.jsonl"
    before_hash, before_lines = _sha(transcript), len(transcript.read_text().splitlines())
    compacted = [{"role": "user", "content": "[摘要] 已完成 0-6"},
                 {"role": "assistant", "content": "继续"},
                 {"role": "user", "content": "msg9"}]
    s.replace_context(compacted, summary="已完成 0-6", trigger="token_budget",
                      tokens_before=30000, turn_id="t3")
    assert _sha(transcript) == before_hash          # 完整转录不被改写
    assert len(transcript.read_text().splitlines()) == before_lines
    ctx = json.loads((d / "context.json").read_text(encoding="utf-8"))
    assert ctx["messages"] == compacted
    comp_lines = (d / "compactions.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(comp_lines) == 1
    c = json.loads(comp_lines[0])
    assert c["trigger"] == "token_budget" and c["tokens_before"] == 30000
    assert c["turn_id"] == "t3" and c["summary"] == "已完成 0-6"


def test_resume_prefers_context(tmp_path, monkeypatch):
    s = _mk_session(tmp_path, monkeypatch)
    for i in range(5):
        s.append_message({"role": "user", "content": f"m{i}"})
    compacted = [{"role": "user", "content": "[摘要]"}, {"role": "assistant", "content": "ok"}]
    s.replace_context(compacted, summary="[摘要]", trigger="token_budget",
                      tokens_before=100, turn_id="t5")
    back = session_mod.Session.resume(s.sid)
    assert back.context_source == "context"
    assert back.messages == compacted


def test_resume_old_session_without_context_falls_back(tmp_path, monkeypatch):
    s = _mk_session(tmp_path, monkeypatch)
    s.append_message({"role": "user", "content": "历史"})
    (tmp_path / "sessions" / s.sid / "context.json").unlink()   # 模拟旧会话无 context
    back = session_mod.Session.resume(s.sid)
    assert back.context_source == "transcript"
    assert back.messages == [{"role": "user", "content": "历史"}]


def test_resume_corrupt_or_mismatched_context_warns_and_falls_back(tmp_path, monkeypatch):
    s = _mk_session(tmp_path, monkeypatch)
    s.append_message({"role": "user", "content": "真转录"})
    cpath = tmp_path / "sessions" / s.sid / "context.json"
    cpath.write_text("{ 坏掉的 json", encoding="utf-8")
    with pytest.warns(UserWarning):
        back = session_mod.Session.resume(s.sid)
    assert back.context_source == "transcript"
    assert back.messages == [{"role": "user", "content": "真转录"}]
    # 会话 id 不匹配也回退并告警，绝不静默采用别的会话的上下文
    cpath.write_text(json.dumps({"version": 1, "session_id": "other", "messages": []}),
                     encoding="utf-8")
    with pytest.warns(UserWarning):
        back2 = session_mod.Session.resume(s.sid)
    assert back2.context_source == "transcript"
