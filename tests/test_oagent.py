"""oagent 移植包测试：权限门禁 / 重试与 NDJSON 聚合 / 遥测 JSONL / 配置脱敏。

全部使用合成夹具：不联网、不起真实 Ollama、不读真实 ~/.oagent
（涉及数据目录的用例把 config 里的路径 monkeypatch 到 tmp_path，
或在子进程里用 OAGENT_HOME 覆盖后重新推导）。
凭据形态一律运行期拼接，源码里不出现明文赋值形态（过本仓 secret 门禁）。
跑法：cd 工程根 && python3 -m pytest tests/test_oagent.py -q
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from oagent import cli, config, session as session_mod, tools
from oagent import ollama as ollama_mod
from oagent.ollama import (BACKOFF_S, ModelError, Ollama, aggregate_stream,
                           backoff_delay, classify_failure, is_retryable_status,
                           parse_ndjson, will_retry)
from oagent.telemetry import Telemetry

# ── 拼出来的凭据形态（源码里不出现任何连续可被正则吃掉的串）───────────


def sk_like() -> str:
    return "sk-" + "aB3xY9pQ2mZ7vL4k"


def aws_like() -> str:
    return "AKIA" + "Q7EX" + "AMP" + "LE5K" + "3NVPZ"


def pwd_like() -> str:
    return "pass" + "word" + "=" + "hunter22xyz"


def api_key_like() -> str:
    return "api" + "_key" + "=" + "SuperSecret123"


def jwt_like() -> str:
    return ("eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0NSJ9"
            + "." + "sig12345")


def uri_creds() -> str:
    return "postgres" + "://" + "svc" + ":" + "Passw0rd123" + "@db-01/app"


# ── 1. 权限门禁：classify / decide ──────────────────────────────────


def test_classify_readonly_shell_is_safe(tmp_path):
    assert tools.classify("shell", {"command": "ls -la"}, str(tmp_path)) == ("safe", "只读命令")
    assert tools.classify("shell", {"command": "git status"}, str(tmp_path))[0] == "safe"


def test_classify_mutating_shapes(tmp_path):
    cwd = str(tmp_path)
    assert tools.classify("shell", {"command": "make install"}, cwd)[0] == "mutating"
    risk, reason = tools.classify("write_file", {"path": "notes.md", "content": "x"}, cwd)
    assert risk == "mutating" and reason
    assert tools.classify("read_file", {"path": "notes.md"}, cwd) == ("safe", "")
    assert tools.classify("no_such_tool", {}, cwd)[0] == "mutating"


@pytest.mark.parametrize("cmd", [
    "rm -rf /",
    "git push --force origin main",
    "shutdown -h now",
    "chmod -R 777 /",
    "git reset --hard HEAD~3",
])
def test_classify_always_confirm_patterns_are_dangerous(tmp_path, cmd):
    risk, reason = tools.classify("shell", {"command": cmd}, str(tmp_path))
    assert risk == "dangerous", cmd
    assert reason


def test_decide_plan_mode_allows_readonly_tools(tmp_path):
    cwd = str(tmp_path)
    assert tools.decide("read_file", {"path": "notes.md"}, cwd, "plan") == ("allow", "policy", "")
    assert tools.decide("list_dir", {}, cwd, "plan")[:2] == ("allow", "policy")
    assert tools.decide("search", {"pattern": "TODO"}, cwd, "plan")[0] == "allow"


def test_decide_plan_mode_denies_shell_and_writes(tmp_path):
    """plan 模式只放行只读「工具」：shell（哪怕只读命令）与写文件一律拒绝。"""
    cwd = str(tmp_path)
    decision, source, ask = tools.decide("shell", {"command": "ls -la"}, cwd, "plan")
    assert (decision, source) == ("deny", "policy") and "plan" in ask
    assert tools.decide("write_file", {"path": "a.txt", "content": "x"}, cwd, "plan")[0] == "deny"
    assert tools.decide("edit_file", {"path": "a.txt", "old_string": "a",
                                      "new_string": "b"}, cwd, "plan")[0] == "deny"


def test_decide_ask_mode_allows_readonly_shell(tmp_path):
    assert tools.decide("shell", {"command": "cat README.md"}, str(tmp_path), "ask") \
        == ("allow", "policy", "")


@pytest.mark.parametrize("tool_name,args", [
    ("write_file", {"path": "a.txt", "content": "x"}),
    ("edit_file", {"path": "a.txt", "old_string": "a", "new_string": "b"}),
    ("shell", {"command": "make install"}),
])
def test_decide_ask_mode_confirms_mutating(tmp_path, tool_name, args):
    decision, source, ask = tools.decide(tool_name, args, str(tmp_path), "ask")
    assert decision == "confirm", tool_name
    assert source is None and ask          # 需要人工裁决，没有策略来源


@pytest.mark.parametrize("mode", ["ask", "auto", "yolo", "plan", "nonsense"])
def test_decide_dangerous_is_never_auto_allowed(tmp_path, mode):
    """危险命令在 yolo/auto 下也必须人工确认（plan 下直接拒绝），任何模式都不 allow。"""
    decision, source, ask = tools.decide("shell", {"command": "rm -rf /"},
                                         str(tmp_path), mode)
    assert decision != "allow"
    assert decision in ("confirm", "deny")
    if decision == "confirm":
        assert source is None and "危险操作" in ask


def test_decide_auto_allows_plain_mutating(tmp_path):
    decision, source, _ = tools.decide("write_file", {"path": "a.txt", "content": "x"},
                                       str(tmp_path), "auto")
    assert (decision, source) == ("allow", "policy")


@pytest.mark.parametrize("target", ["~/.ssh/id_rsa", ".aws/credentials", "/etc/shadow"])
def test_sensitive_path_is_never_allowed(tmp_path, target):
    """敏感路径读取：ask/auto → confirm，plan → deny，永不 allow。"""
    cwd = str(tmp_path)
    risk, reason = tools.classify("read_file", {"path": target}, cwd)
    assert risk == "dangerous" and "敏感" in reason
    assert tools.decide("read_file", {"path": target}, cwd, "ask")[0] == "confirm"
    assert tools.decide("read_file", {"path": target}, cwd, "auto")[0] == "confirm"
    assert tools.decide("read_file", {"path": target}, cwd, "plan")[0] == "deny"


def test_sensitive_write_is_dangerous(tmp_path):
    risk, reason = tools.classify("write_file", {"path": "~/.ssh/authorized_keys"},
                                  str(tmp_path))
    assert risk == "dangerous" and "敏感" in reason
    assert tools.decide("write_file", {"path": "~/.ssh/authorized_keys"},
                        str(tmp_path), "auto")[0] == "confirm"


def test_sensitive_shell_outside_readonly_whitelist_is_dangerous(tmp_path):
    cwd = str(tmp_path)
    risk, reason = tools.classify("shell", {"command": "tar czf /tmp/k.tgz ~/.ssh/id_rsa"}, cwd)
    assert risk == "dangerous" and "敏感" in reason
    assert tools.decide("shell", {"command": "rm -rf ~/.aws/ && echo ok"}, cwd, "auto")[0] \
        == "confirm"


def test_sensitive_path_wins_over_readonly_whitelist(tmp_path):
    """只读白名单不得成为读凭据的通行证。

    移植过来的源语义是先查只读白名单、后查敏感路径，于是 `cat ~/.ssh/id_rsa` 命中
    `cat` 被判 safe，在 ask 模式下直接放行——等于把私钥读进会话上下文，违反「凭据不进
    对话」。这里钉住收紧后的语义：敏感路径检查优先，判 dangerous → 需人工确认。
    """
    cwd = str(tmp_path)
    for cmd in ("cat ~/.ssh/id_rsa", "head -50 ~/.aws/credentials",
                "less ~/.gnupg/pubring.kbx", "grep TOKEN ~/proj/.env",
                "tail -f /var/app/auth.json", "cat ~/.netrc"):
        risk, reason = tools.classify("shell", {"command": cmd}, cwd)
        assert risk == "dangerous", f"{cmd!r} 应判 dangerous，实际 {risk}"
        assert "敏感" in reason
        assert tools.decide("shell", {"command": cmd}, cwd, "ask")[0] == "confirm", \
            f"{cmd!r} 在 ask 模式下不该自动放行"
        # auto 模式同样要拦：自动化任务里更不能静默读凭据
        assert tools.decide("shell", {"command": cmd}, cwd, "auto")[0] == "confirm"
    # 非敏感路径的只读命令仍然免确认，收紧不能把正常观察能力一起废掉
    assert tools.classify("shell", {"command": "cat README.md"}, cwd) == ("safe", "只读命令")
    assert tools.decide("shell", {"command": "ls -la"}, cwd, "ask")[0] == "allow"


def test_brief_and_tool_schemas_stay_consistent():
    assert tools.TOOL_NAMES == ["shell", "read_file", "write_file", "edit_file",
                                "list_dir", "search"]
    assert set(tools.HANDLERS) == set(tools.TOOL_NAMES)
    assert tools.READONLY_TOOLS <= set(tools.TOOL_NAMES)
    assert tools._brief("shell", {"command": "ls"}) == "ls"
    assert tools._brief("write_file", {"path": "a.txt"}) == "a.txt"


# ── 2. ollama：重试/退避决策 + NDJSON 流聚合（纯函数，不碰 socket）──


def test_retryable_status_table():
    assert is_retryable_status(408) and is_retryable_status(429)
    assert is_retryable_status(500) and is_retryable_status(503)
    assert not is_retryable_status(400) and not is_retryable_status(404)
    assert not is_retryable_status(None)        # 网络层失败没有状态码


def test_will_retry_needs_retryable_and_budget():
    assert will_retry(True, 1, 3) and will_retry(True, 2, 3)
    assert not will_retry(True, 3, 3)           # 次数用尽
    assert not will_retry(False, 1, 3)          # 不可重试（400 / 响应格式错）
    assert not will_retry(True, 1, 1)


def test_backoff_delay_grows_then_caps():
    assert [backoff_delay(i) for i in (1, 2, 3, 4, 9)] == [2.0, 5.0, 10.0, 10.0, 10.0]
    assert backoff_delay(0) == BACKOFF_S[0]     # 非法序号不越界


def test_classify_failure_maps_each_shape():
    assert classify_failure(ModelError("boom", status=503, retryable=True)) \
        == (503, True, "boom")

    status, retryable, text = classify_failure(urllib.error.HTTPError(
        "http://127.0.0.1:11434/api/chat", 429, "Too Many Requests", {}, None))
    assert status == 429 and retryable and "429" in text

    status, retryable, _ = classify_failure(urllib.error.HTTPError(
        "http://127.0.0.1:11434/api/chat", 400, "Bad Request", {}, None))
    assert status == 400 and not retryable

    assert classify_failure(urllib.error.URLError(ConnectionRefusedError()))[:2] == (None, True)
    assert classify_failure(TimeoutError("timed out"))[1] is True
    status, retryable, text = classify_failure(ValueError("bad json"))
    assert (status, retryable) == (None, False) and "bad response format" in text


def _stream(*chunks):
    """合成 NDJSON 响应流：BytesIO 与 urllib 的 HTTPResponse 一样按行可迭代。"""
    body = b"".join(json.dumps(c, ensure_ascii=False).encode("utf-8") + b"\n" for c in chunks)
    return io.BytesIO(body)


def test_parse_ndjson_handles_bytes_str_and_blank_lines():
    rows = list(parse_ndjson([b'{"a": 1}\n', "\n", '  {"b": 2}  ', b""]))
    assert rows == [{"a": 1}, {"b": 2}]
    with pytest.raises(ValueError):
        list(parse_ndjson([b'{"a": ', "{ 坏掉的 json"]))     # 坏行 → ValueError（不可重试）


def test_aggregate_stream_concatenates_content_and_fires_deltas():
    deltas = []
    agg = aggregate_stream(parse_ndjson(_stream(
        {"message": {"role": "assistant", "content": "你好"}, "done": False},
        {"message": {"role": "assistant", "content": "，世界"}, "done": False},
        {"done": True, "done_reason": "stop", "prompt_eval_count": 120, "eval_count": 34,
         "total_duration": 1500, "prompt_eval_duration": 900, "eval_duration": 600,
         "load_duration": 10, "model": "final-model"},
    )), model="request-model", on_delta=deltas.append)
    assert agg["message"] == {"role": "assistant", "content": "你好，世界"}
    assert deltas == ["你好", "，世界"]
    assert agg["done"] is True and agg["done_reason"] == "stop"
    assert agg["prompt_eval_count"] == 120 and agg["eval_count"] == 34
    assert agg["total_duration"] == 1500 and agg["load_duration"] == 10
    assert agg["model"] == "final-model"        # 终帧 model 覆盖请求里的
    assert "tool_calls" not in agg["message"]


def test_aggregate_stream_dedups_tool_calls_and_fills_done_reason():
    tc = {"function": {"name": "shell", "arguments": {"command": "ls"}}}
    agg = aggregate_stream(parse_ndjson(_stream(
        {"message": {"role": "assistant", "content": "", "tool_calls": [tc]}, "done": False},
        {"message": {"role": "assistant", "tool_calls": [tc]}, "done": False},   # 重复帧
        {"done": True},
    )), model="m")
    assert agg["message"]["tool_calls"] == [tc]
    assert agg["done_reason"] == "tool_calls"   # 终帧没给 reason 时按工具调用补齐


def test_aggregate_stream_without_done_frame_is_retryable():
    with pytest.raises(ModelError) as ei:
        aggregate_stream(parse_ndjson(_stream({"message": {"content": "半截"}})))
    assert ei.value.retryable is True


def test_aggregate_stream_error_chunk_is_not_retryable():
    with pytest.raises(ModelError) as ei:
        aggregate_stream(parse_ndjson(_stream({"error": "model not found"})))
    assert ei.value.retryable is False and "model not found" in ei.value.message


def _fake_client(monkeypatch, stream_impl=None, once_impl=None,
                 host="http://127.0.0.1:11434/"):
    """把 HTTP 层换成合成实现：只测 chat() 的重试编排，不开 socket。"""
    sleeps = []
    monkeypatch.setattr(ollama_mod.time, "sleep", sleeps.append)
    client = Ollama(host=host, timeout=5)
    if stream_impl is not None:
        monkeypatch.setattr(client, "_chat_stream", stream_impl)
    if once_impl is not None:
        monkeypatch.setattr(client, "_chat_once", once_impl)
    return client, sleeps


def test_chat_retries_then_succeeds(monkeypatch):
    calls = {"n": 0}
    attempts = []

    def stream_impl(payload, on_delta, timeout=None):
        calls["n"] += 1
        if calls["n"] < 3:
            raise ModelError("503 from ollama", status=503, retryable=True)
        return {"message": {"role": "assistant", "content": "收敛了"}, "done": True,
                "done_reason": "stop", "prompt_eval_count": 10, "eval_count": 2,
                "total_duration": 1, "prompt_eval_duration": 1, "eval_duration": 1,
                "model": payload["model"]}

    client, sleeps = _fake_client(monkeypatch, stream_impl)
    resp = client.chat("test-model", [{"role": "user", "content": "hi"}],
                       stream=True, max_attempts=3, on_attempt=attempts.append)
    assert calls["n"] == 3 and resp["attempts"] == 3
    assert resp["message"]["content"] == "收敛了" and resp["wall_ms"] >= 0
    assert [a["attempt"] for a in attempts] == [1, 2]     # 成功那次不上报
    assert all(a["will_retry"] and a["retryable"] and a["status"] == 503 for a in attempts)
    assert all(a["max_attempts"] == 3 for a in attempts)
    assert sleeps == [BACKOFF_S[0], BACKOFF_S[1]]         # 退避按序递增


def test_chat_gives_up_when_attempts_exhausted(monkeypatch):
    attempts = []

    def stream_impl(payload, on_delta, timeout=None):
        raise ModelError("connection refused/reset: ConnectionRefusedError", retryable=True)

    client, sleeps = _fake_client(monkeypatch, stream_impl)
    with pytest.raises(ModelError) as ei:
        client.chat("m", [{"role": "user", "content": "hi"}], max_attempts=2,
                    on_attempt=attempts.append)
    assert ei.value.retryable is True
    assert [a["will_retry"] for a in attempts] == [True, False]
    assert len(sleeps) == 1                                # 最后一次不再等待


def test_chat_does_not_retry_non_retryable(monkeypatch):
    attempts = []

    def once_impl(payload, timeout=None):
        raise ModelError("bad request", status=400, retryable=False)

    client, sleeps = _fake_client(monkeypatch, once_impl=once_impl)
    with pytest.raises(ModelError) as ei:
        client.chat("m", [], stream=False, max_attempts=3, on_attempt=attempts.append)
    assert ei.value.status == 400
    assert len(attempts) == 1 and attempts[0]["will_retry"] is False
    assert sleeps == []


def test_chat_payload_shape_and_non_stream_path(monkeypatch):
    seen = {}

    def once_impl(payload, timeout=None):
        seen.update(payload)
        return {"message": {"role": "assistant", "content": "ok"}, "done": True}

    client, _ = _fake_client(monkeypatch, once_impl=once_impl)
    resp = client.chat("m", [{"role": "user", "content": "hi"}],
                       tools=[{"type": "function", "function": {"name": "shell"}}],
                       options={"num_ctx": 4096}, stream=False, keep_alive="10m")
    assert resp["attempts"] == 1 and resp["message"]["content"] == "ok"
    assert seen["model"] == "m" and seen["stream"] is False
    assert seen["keep_alive"] == "10m" and seen["options"]["num_ctx"] == 4096
    assert seen["tools"][0]["function"]["name"] == "shell"


def test_client_host_trailing_slash_stripped():
    assert Ollama(host="http://127.0.0.1:11434/").host == "http://127.0.0.1:11434"


# ── 3. 遥测：一行一事件的 JSONL ─────────────────────────────────────

REQUIRED_KEYS = {"schema_version", "event_id", "ts", "seq", "level", "type",
                 "session_id", "run_id", "data"}
OPTIONAL_KEYS = {"turn_id", "loop_id", "request_id", "tool_call_id"}


def test_emit_writes_one_jsonl_line_per_event(tmp_path):
    path = tmp_path / "segments" / "run.jsonl"          # 父目录由 Telemetry 自建
    tel = Telemetry(str(path))
    tel.emit("turn.started", {"model": "m"}, turn_id="t1")
    tel.emit("model.request.started", {"model": "m"}, turn_id="t1",
             loop_id="t1-s1", request_id="r1")
    tel.emit("tool.execution.finished", {"tool_name": "shell", "status": "success"},
             turn_id="t1", loop_id="t1-s1", tool_call_id="tc-1", level="error")
    tel.emit("turn.finished", "不是 dict", turn_id="t1", level="warn")
    tel.close()

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4                              # 一次 emit 一行
    recs = [json.loads(line) for line in lines]
    assert [r["type"] for r in recs] == ["turn.started", "model.request.started",
                                         "tool.execution.finished", "turn.finished"]
    assert [r["seq"] for r in recs] == [1, 2, 3, 4]
    for rec in recs:
        assert REQUIRED_KEYS <= set(rec) <= REQUIRED_KEYS | OPTIONAL_KEYS
        assert isinstance(rec["data"], dict) and rec["ts"]
        assert rec["level"] in ("info", "warn", "error")
    assert recs[0]["schema_version"] == "oagent.events.v1"
    assert "loop_id" not in recs[0] and "tool_call_id" not in recs[0]
    assert recs[1]["request_id"] == "r1" and recs[2]["tool_call_id"] == "tc-1"
    assert recs[3]["data"] == {} and recs[3]["level"] == "warn"   # 非 dict 归一成空 dict


def test_emit_returns_record_and_echoes_only_when_asked(tmp_path, capsys):
    tel = Telemetry(str(tmp_path / "run.jsonl"), echo=True)
    rec = tel.emit("loop.iteration.started", {"request_index": 1}, loop_id="t1-s1")
    tel.close()
    assert rec["type"] == "loop.iteration.started" and rec["loop_id"] == "t1-s1"
    assert "[event] loop.iteration.started" in capsys.readouterr().out


def test_emit_redacts_secret_shapes_before_writing(tmp_path):
    """data 里的凭据形态落盘前被替换：真值不进 JSONL，结构不变。"""
    secret, cred = sk_like(), pwd_like()
    path = tmp_path / "run.jsonl"
    tel = Telemetry(str(path))
    rec = tel.emit("tool.requested", {
        "tool_name": "shell",
        "args": {"command": f"export {cred} && curl -H 'Authorization: Bearer {secret}'"},
        "nested": [secret, {"k": cred}],
    }, turn_id="t1", tool_call_id="tc-1")
    tel.close()

    blob = path.read_text(encoding="utf-8")
    assert "aB3xY9pQ2mZ7vL4k" not in blob and "hunter22xyz" not in blob
    assert "[REDACTED" in blob
    assert set(rec) == REQUIRED_KEYS | {"turn_id", "tool_call_id"}
    assert rec["data"]["tool_name"] == "shell"           # 只换值，不动键
    assert "aB3xY9pQ2mZ7vL4k" not in json.dumps(rec, ensure_ascii=False)


# ── 4. 配置：mask / redact 永不泄露 ─────────────────────────────────


def test_mask_keeps_only_prefix_and_length():
    secret = aws_like()
    masked = config.mask(secret)
    assert secret not in masked and masked[:2] == secret[:2]
    assert f"len={len(secret)}" in masked
    assert config.mask("") == "" and config.mask(None) == ""
    assert config.mask("x") == "x*** (len=1)"


@pytest.mark.parametrize("build", [sk_like, aws_like, pwd_like, api_key_like,
                                   jwt_like, uri_creds])
def test_redact_never_leaks_secret_value(build):
    secret = build()
    out = config.redact(f"prefix {secret} suffix")
    assert secret not in out
    assert "[REDACTED" in out
    assert out.startswith("prefix ") and out.endswith(" suffix")


def test_redact_recurses_and_keeps_shape():
    secret = sk_like()
    payload = {"cmd": f"echo {secret}", "list": [secret, 1, True, None],
               "n": 3, "ok": True}
    out = config.redact(payload)
    assert set(out) == set(payload)
    assert isinstance(out["list"], list) and out["list"][1:] == [1, True, None]
    assert secret not in json.dumps(out, ensure_ascii=False, default=str)
    assert config.redact(42) == 42 and config.redact(None) is None


# ── 5. 配置路径运行期推导 + 用户配置读取 ────────────────────────────

_PATH_DUMP = ("import json, oagent.config as c; print(json.dumps(["
              "c.OAGENT_HOME, c.SESSIONS_DIR, c.LOGS_ROOT, c.LESSONS_DIR,"
              " c.PROMOTED_LESSONS, c.CONFIG_FILE]))")


def _paths_in_subprocess(cwd, home=None):
    """在子进程里重新 import 配置：证明路径是运行期推导的，不是源码里的常量。"""
    env = {k: v for k, v in os.environ.items() if k != "OAGENT_HOME"}
    env["PYTHONPATH"] = str(REPO_ROOT)
    if home is not None:
        env["OAGENT_HOME"] = str(home)
    proc = subprocess.run([sys.executable, "-c", _PATH_DUMP], capture_output=True,
                          text=True, env=env, cwd=str(cwd), check=True)
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_oagent_home_override_redirects_every_path(tmp_path):
    home = tmp_path / "oa-home"
    paths = _paths_in_subprocess(tmp_path, home=home)
    assert paths[0] == str(home)
    assert all(p.startswith(str(home)) for p in paths), paths


def test_default_paths_derive_from_user_home(tmp_path):
    paths = _paths_in_subprocess(tmp_path)
    home = str(Path.home())
    assert paths[0] == str(Path.home() / ".oagent")
    assert all(p.startswith(home) for p in paths), paths


def test_load_user_config_defaults_overrides_and_corruption(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(config, "CONFIG_FILE", str(cfg_file))
    cfg = config.load_user_config()                       # 文件缺失 → 全默认
    assert cfg["model"] == config.DEFAULT_MODEL and cfg["mode"] == config.DEFAULT_MODE
    assert cfg["host"] == config.OLLAMA_HOST

    cfg_file.write_text(json.dumps({"model": "m1", "mode": "plan", "max_steps": 5,
                                    "ctx": 1024, "temperature": 0.1,
                                    "host": "http://127.0.0.1:1"}), encoding="utf-8")
    assert config.load_user_config() == {"model": "m1", "mode": "plan", "max_steps": 5,
                                         "ctx": 1024, "temperature": 0.1,
                                         "host": "http://127.0.0.1:1",
                                         "task_timeout": config.DEFAULT_TASK_TIMEOUT_S,
                                         "prompt_profiles": {}}

    cfg_file.write_text(json.dumps({"mode": "bogus"}), encoding="utf-8")
    assert config.load_user_config()["mode"] == config.DEFAULT_MODE   # 非法模式回落
    cfg_file.write_text("{ 坏掉的 json", encoding="utf-8")
    assert config.load_user_config()["model"] == config.DEFAULT_MODEL  # 损坏静默用默认


def test_lessons_text_optional_and_capped(tmp_path, monkeypatch):
    promoted = tmp_path / "promoted.md"
    monkeypatch.setattr(config, "PROMOTED_LESSONS", str(promoted))
    assert config.lessons_text() == ""                    # 文件不存在
    promoted.write_text("  要点一  ", encoding="utf-8")
    text = config.lessons_text()
    assert "既往经验教训" in text and text.endswith("要点一")
    promoted.write_text("x" * 50, encoding="utf-8")
    capped = config.lessons_text(cap=10)
    assert "…(截断)" in capped and len(capped) < 50


# ── 6. 工具文件操作与会话（只在 tmp_path 内）────────────────────────


def test_write_read_edit_roundtrip(tmp_path):
    cwd = str(tmp_path)
    ok, out, meta = tools.tool_write_file({"path": "a/b.txt", "content": "l1\nl2\nl3\n"}, cwd)
    assert ok and "创建" in out and meta["output_bytes"] == 9
    ok, out, _ = tools.tool_read_file({"path": "a/b.txt", "offset": 2}, cwd)
    assert ok and out.startswith("2\tl2")
    ok, out, _ = tools.tool_edit_file({"path": "a/b.txt", "old_string": "l2",
                                       "new_string": "L2"}, cwd)
    assert ok and "已修改" in out
    ok, out, _ = tools.tool_edit_file({"path": "a/b.txt", "old_string": "缺失片段",
                                       "new_string": "x"}, cwd)
    assert not ok and "未在文件中找到" in out
    ok, out, _ = tools.tool_list_dir({"path": "."}, cwd)
    assert ok and "a/" in out                            # 顶层只有目录 a
    ok, out, _ = tools.tool_list_dir({"path": "a", "recursive": True}, cwd)
    assert ok and "b.txt" in out
    ok, out, _ = tools.tool_list_dir({"path": "nope"}, cwd)
    assert not ok and "目录不存在" in out


def test_read_file_missing_and_output_cap(tmp_path):
    ok, out, _ = tools.tool_read_file({"path": "nope.txt"}, str(tmp_path))
    assert not ok and "文件不存在" in out
    long_text = "x" * (config.OUTPUT_CAP + 100)
    capped = tools._cap(long_text)
    assert len(capped) < len(long_text) and "中间省略" in capped
    assert tools._cap(None) == ""


def test_session_create_and_resume_in_tmp_home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SESSIONS_DIR", str(tmp_path / "sessions"))
    monkeypatch.setattr(config, "LOGS_ROOT", str(tmp_path / "logs" / "sessions"))
    s = session_mod.Session.create(str(tmp_path), "m1", "ask")
    s.append_message({"role": "user", "content": "把测试跑绿"})
    s.save_meta(title="跑绿测试")
    assert (tmp_path / "sessions" / s.sid / "messages.jsonl").is_file()
    assert (tmp_path / "sessions" / s.sid / "meta.json").is_file()
    assert s.next_turn_id() == "t1"

    back = session_mod.Session.resume(s.sid[:8], model="m2")   # 前缀匹配恢复
    assert back.sid == s.sid and back.model == "m2" and back.restored is True
    assert back.messages == [{"role": "user", "content": "把测试跑绿"}]  # ts 被剥掉
    rows = session_mod.list_sessions()
    assert rows[0]["session_id"] == s.sid and rows[0]["title"] == "跑绿测试"
    with pytest.raises(FileNotFoundError):
        session_mod.Session.resume("不存在的会话")


# ── 7. CLI：--help 退出 0；成功 0 / 失败 1 ─────────────────────────


def test_cli_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["--help"])
    assert ei.value.code == 0
    assert "usage: oagent" in capsys.readouterr().out


class _FakeArgs:
    def __init__(self, rc):
        self.rc = rc

    def func(self, _args):
        return self.rc


class _FakeParser:
    def __init__(self, args):
        self.args = args

    def parse_args(self, argv):
        return self.args


@pytest.mark.parametrize("rc,expected", [(0, 0), (None, 0), (1, 1)])
def test_main_exit_code_contract(monkeypatch, rc, expected):
    """main() 只透传子命令返回码：成功（0 / None）→ 0，失败 → 1。"""
    monkeypatch.setattr(cli, "build_parser", lambda: _FakeParser(_FakeArgs(rc)))
    with pytest.raises(SystemExit) as ei:
        cli.main([])
    assert ei.value.code == expected


def test_run_without_task_fails_without_touching_network(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "CONFIG_FILE", str(tmp_path / "config.json"))
    args = cli.build_parser().parse_args(["run"])
    assert cli.cmd_run(args) == 1
    assert "缺少任务描述" in capsys.readouterr().err
    assert not (tmp_path / "sessions").exists()          # 没有建会话


def test_sessions_command_uses_configured_dir_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "SESSIONS_DIR", str(tmp_path / "sessions"))
    args = cli.build_parser().parse_args(["sessions", "--json"])
    assert cli.cmd_sessions(args) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_parser_wires_yolo_and_mode_choices():
    args = cli.build_parser().parse_args(["run", "把测试跑绿", "--yolo", "--json",
                                          "--non-interactive"])
    assert args.yolo is True and args.json is True and args.non_interactive is True
    assert args.func is cli.cmd_run and args.task == "把测试跑绿"
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["run", "--mode", "bogus"])   # choices 受 config.MODES 约束


# ── 8. 路径与 shell 权限收紧（Task 5）─────────────────────────────
def test_resolve_path_inside_ok_and_outside_raises(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("hi", encoding="utf-8")
    assert tools.resolve_path(str(root), "a.txt") == os.path.realpath(str(root / "a.txt"))
    assert tools.resolve_path(str(root), "./sub/../a.txt") == os.path.realpath(str(root / "a.txt"))
    with pytest.raises(PermissionError) as ei:
        tools.resolve_path(str(root), "../outside.txt")
    assert "path_outside_workspace" in str(ei.value)


def test_resolve_path_symlink_escape_rejected(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    outside = tmp_path / "secret_dir"
    outside.mkdir()
    link = root / "link.txt"
    os.symlink(str(outside / "secret.txt"), str(link))
    with pytest.raises(PermissionError):
        tools.resolve_path(str(root), "link.txt")


@pytest.mark.parametrize("cmd", [
    "cat a.txt > b.txt",          # 重定向
    "ls && rm x",                 # 链式
    "cat $(whoami)",              # 命令替换
    "cat `id`",                   # 反引号
    "cat a.txt\nrm b.txt",        # 换行
])
def test_is_simple_readonly_shell_rejects_composition(cmd):
    assert tools.is_simple_readonly_shell(cmd) is False


@pytest.mark.parametrize("cmd", ["cat file", "rg pattern .", "ls -la", "git status"])
def test_is_simple_readonly_shell_accepts_plain_readonly(cmd):
    assert tools.is_simple_readonly_shell(cmd) is True


@pytest.mark.parametrize("cmd", [
    "cat a.txt > b.txt", "ls && rm x", "cat $(whoami)", "echo hi | tee out.txt",
])
def test_composition_shell_not_safe_in_classify(tmp_path, cmd):
    risk, _ = tools.classify("shell", {"command": cmd}, str(tmp_path))
    assert risk != "safe", cmd


@pytest.mark.parametrize("writable", ["sed", "awk", "xargs", "tee", "python3 -c"])
def test_writable_interpreters_dropped_from_readonly_whitelist(tmp_path, writable):
    risk, _ = tools.classify("shell", {"command": f"{writable} foo bar"}, str(tmp_path))
    assert risk != "safe", writable


@pytest.mark.parametrize("tool_name,args", [
    ("read_file", {"path": "../outside.txt"}),
    ("write_file", {"path": "../escape.txt", "content": "x"}),
    ("edit_file", {"path": "../x", "old_string": "a", "new_string": "b"}),
])
def test_outside_workspace_not_allowed_by_decide(tmp_path, tool_name, args):
    assert tools.decide(tool_name, args, str(tmp_path), "auto")[0] != "allow"
    assert tools.decide(tool_name, args, str(tmp_path), "ask")[0] == "confirm"
    assert tools.decide(tool_name, args, str(tmp_path), "plan")[0] == "deny"


def test_file_handlers_reject_outside_path(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    ok, out, _ = tools.tool_read_file({"path": "../secret"}, str(root))
    assert not ok and "工作区" in out
    ok, out, _ = tools.tool_write_file({"path": "../escape", "content": "x"}, str(root))
    assert not ok and "工作区" in out


def test_handler_layer_blocks_symlink_escape(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    link = root / "link"
    os.symlink(str(tmp_path / "outside_secret.txt"), str(link))
    ok, out, _ = tools.tool_read_file({"path": "link"}, str(root))
    assert not ok and "工作区" in out
