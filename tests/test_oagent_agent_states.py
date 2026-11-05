"""Agent 九态执行链测试：终态判定、每回合计数隔离、总 deadline、非交互拒绝。

全部用 fake Ollama：不联网、不读真实 ~/.oagent（数据目录 monkeypatch 到 tmp_path）。
跑法：cd 工程根 && python3 -m pytest tests/test_oagent_agent_states.py -q
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from oagent import config, session as session_mod
from oagent.agent import Agent
from oagent.ollama import ModelError


class FakeOllama:
    """按脚本返回预设响应；脚本元素是 dict 则返回，是 Exception 则抛出。"""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def chat(self, model, messages, **kw):
        self.calls.append(kw)
        if not self.script:
            raise AssertionError("fake Ollama 脚本已耗尽")
        nxt = self.script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _mk(tmp_path, monkeypatch, model="m", mode="ask", interactive=True, **agentkw):
    monkeypatch.setattr(config, "SESSIONS_DIR", str(tmp_path / "sessions"))
    monkeypatch.setattr(config, "LOGS_ROOT", str(tmp_path / "logs" / "sessions"))
    s = session_mod.Session.create(str(tmp_path), model, mode)
    return s


def _resp(content="", tool_calls=None, in_tok=10, out_tok=5):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"message": msg, "done": True, "done_reason": "tool_calls" if tool_calls else "stop",
            "prompt_eval_count": in_tok, "eval_count": out_tok, "model": "m"}


def _tool(name, args, tcid="tc1"):
    return {"id": tcid, "function": {"name": name, "arguments": args}}


def _agent(tmp_path, monkeypatch, script, **kw):
    s = _mk(tmp_path, monkeypatch)
    fake = FakeOllama(script)
    a = Agent(s, fake, model="m", quiet=True, **kw)
    return a, s, fake


def _read_events(s):
    lines = Path(s.events_path).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


# ── 每回合计数隔离：两个连续 turn 不累积 ──────────────────────────
def test_two_turns_do_not_accumulate_counts(tmp_path, monkeypatch):
    a, s, fake = _agent(tmp_path, monkeypatch, [
        _resp(content="第一回合完成"),
        _resp(content="第二回合完成"),
    ])
    r1 = a.run_turn("任务一")
    r2 = a.run_turn("任务二")
    assert r1["status"] == "success" and r2["status"] == "success"
    assert r1["model_req"] == 1 and r2["model_req"] == 1     # 不累积成 2
    assert r2["in_tok"] == 10


# ── 九态终态覆盖 ────────────────────────────────────────────────
def test_success_terminal(tmp_path, monkeypatch):
    a, s, fake = _agent(tmp_path, monkeypatch, [_resp(content="搞定")])
    r = a.run_turn("做个事")
    assert r["status"] == "success"
    snap = [e for e in _read_events(s) if e["type"] == "turn.finished"][-1]
    assert snap["data"]["status"] == "success"
    assert snap["data"]["run_id"] == s.run_id and snap["data"]["turn_id"] == r["turn_id"]


def test_failed_on_model_unavailable(tmp_path, monkeypatch):
    a, s, fake = _agent(tmp_path, monkeypatch,
                        [ModelError("connection refused/reset: ConnectionRefusedError",
                                    error_type="model_unavailable")])
    r = a.run_turn("会失败")
    assert r["status"] == "failed" and r["error_type"] == "model_unavailable"


def test_quota_limited_on_429(tmp_path, monkeypatch):
    a, s, fake = _agent(tmp_path, monkeypatch,
                        [ModelError("too many requests", status=429, error_type="quota_limited")])
    r = a.run_turn("限流")
    assert r["status"] == "quota_limited" and r["error_type"] == "quota_limited"


def test_timeout_on_service_timeout(tmp_path, monkeypatch):
    a, s, fake = _agent(tmp_path, monkeypatch,
                        [ModelError("timeout: read timed out", error_type="service_timeout")])
    r = a.run_turn("超时")
    assert r["status"] == "timeout" and r["error_type"] == "service_timeout"


def test_deadline_expiry_yields_timeout(tmp_path, monkeypatch):
    # task_timeout=极小，第一次 deadline.check 前 clock 已越界
    a, s, fake = _agent(tmp_path, monkeypatch, [_resp(content="不该到这")],
                        task_timeout_s=1800)
    # 直接把 deadline 拨到过去触发 TurnTimeout
    import oagent.agent as agent_mod
    a._force_expired = True
    r = a.run_turn("超时任务")
    assert r["status"] == "timeout" and r["error_type"] == "service_timeout"


def test_max_steps_is_planning_nonconvergence(tmp_path, monkeypatch):
    tc = _tool("read_file", {"path": "nope.txt"})
    script = [_resp(tool_calls=[tc]) for _ in range(3)]      # 每步都调工具不收敛
    a, s, fake = _agent(tmp_path, monkeypatch, script, max_steps=2)
    r = a.run_turn("永不收敛")
    assert r["status"] == "failed" and r["error_type"] == "planning_nonconvergence"


def test_keyboard_interrupt_is_interrupted(tmp_path, monkeypatch):
    a, s, fake = _agent(tmp_path, monkeypatch, [_resp(content="x")])

    def boom(*args, **kw):
        raise KeyboardInterrupt()

    monkeypatch.setattr(a.ollama, "chat", boom)
    r = a.run_turn("会被打断")
    assert r["status"] == "interrupted"


def test_noninteractive_confirm_is_denied_without_running_handler(tmp_path, monkeypatch):
    ran = {"n": 0}
    real = config  # noqa
    from oagent import tools as tools_mod

    def spy(args, cwd):
        ran["n"] += 1
        return True, "ok", {}
    monkeypatch.setitem(tools_mod.HANDLERS, "write_file", spy)

    a, s, fake = _agent(tmp_path, monkeypatch,
                        [_resp(tool_calls=[_tool("write_file", {"path": "x.txt", "content": "y"})]),
                         _resp(content="不该走到这")],
                        interactive=False, mode="ask")
    r = a.run_turn("写文件")
    assert r["status"] == "denied"
    assert ran["n"] == 0                                    # handler 未执行
    assert len(fake.calls) == 1                             # denied 后不再请求模型


def test_repeated_same_tool_failure_is_tool_waste(tmp_path, monkeypatch):
    from oagent import tools as tools_mod

    def failing(args, cwd):
        return False, "boom", {"exit_code": 1}
    monkeypatch.setitem(tools_mod.HANDLERS, "shell", failing)

    tc = _tool("shell", {"command": "make", "timeout": 5})
    script = [_resp(tool_calls=[tc]) for _ in range(5)]
    a, s, fake = _agent(tmp_path, monkeypatch, script, mode="auto", max_steps=6)
    r = a.run_turn("反复失败")
    assert r["status"] == "failed" and r["error_type"] == "repeated_tool_waste"


def test_telemetry_write_failure_is_nonzero(tmp_path, monkeypatch):
    a, s, fake = _agent(tmp_path, monkeypatch, [_resp(content="成功但落盘失败")])
    # 让 turn.finished 之前的某个 emit 失败
    from oagent.telemetry import TelemetryError

    def boom(*args, **kw):
        raise TelemetryError("disk full")
    monkeypatch.setattr(a.tel, "emit", boom)
    r = a.run_turn("会触发遥测失败")
    assert r["status"] == "failed" and r["error_type"] == "telemetry_write_failed"


def test_run_lifecycle_events_present(tmp_path, monkeypatch):
    a, s, fake = _agent(tmp_path, monkeypatch, [_resp(content="好")])
    a.run_turn("生命周期")
    a.close()
    types = [e["type"] for e in _read_events(s)]
    assert "run.started" in types and "run.heartbeat" in types and "run.finished" in types
