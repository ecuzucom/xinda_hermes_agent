"""hermes_board 全链路测试：合成夹具 → ingest 编排 → 归因 → KPI → 报告 → Web 路由。

只测包自身逻辑，不读取真实 ~/.xxx 会话（HERMES_BOARD_HOME 指临时目录）。
跑法：cd 工程根 && python3 -m pytest tests/test_board.py -q
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import sources as src
from hermes_board import states
from hermes_board.adapters import PARSERS
from hermes_board.adapters.codex import parse as parse_codex
from hermes_board.adapters.qoder import parse as parse_qoder
from hermes_board.derive import derive
from hermes_board.ingest import run_ingest
from hermes_board.issues import analyze
from hermes_board.kpi import kpi
from hermes_board.lessons import extract
from hermes_board.report import build_summary, generate, to_csv, to_markdown
from hermes_board.store import connect, fetch_all, init_db
from hermes_board.util import redact, safe_text

# ── 夹具 ────────────────────────────────────────────────────────────


def _codex_fixture(path: Path) -> None:
    rows = [
        {"type": "session_meta", "timestamp": "2026-11-01T10:00:00Z",
         "payload": {"id": "sess-alpha", "cwd": "/srv/proj-x", "model": "qwen3.5:9b-64k"}},
        {"type": "event_msg", "timestamp": "2026-11-01T10:00:05Z",
         "payload": {"type": "user_message", "message": "把构建修绿"}},
        {"type": "response_item", "timestamp": "2026-11-01T10:00:10Z",
         "payload": {"type": "function_call", "name": "exec_command", "call_id": "c1",
                     "arguments": "mvn package -q"}},
        {"type": "response_item", "timestamp": "2026-11-01T10:00:20Z",
         "payload": {"type": "function_call_output", "call_id": "c1",
                     "output": {"exit_code": 1, "content": "BUILD FAILURE: cannot find artifact"}}},
        {"type": "event_msg", "timestamp": "2026-11-01T10:00:25Z",
         "payload": {"type": "error", "message": "HTTP 429 Too Many Requests from :11434"}},
        {"type": "event_msg", "timestamp": "2026-11-01T10:00:30Z",
         "payload": {"type": "user_message", "message": "继续"}},
        {"type": "response_item", "timestamp": "2026-11-01T10:00:40Z",
         "payload": {"type": "message", "role": "assistant",
                     "model": "qwen3.5:9b-64k",
                     "content": [{"type": "output_text", "text": "已修复并提交"}],
                     "usage": {"input_tokens": 5000, "output_tokens": 300}}},
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def _qoder_fixture(path: Path) -> None:
    rows = [
        {"role": "user", "message": {"content": [{"type": "text", "text": "分析会话日志"}]}},
        {"role": "assistant", "message": {"content": "好的，key=sk-abcdefghijklmnop 会被脱敏"}},  # secret-scan:allow 合成夹具，脱敏路径自检用
    ]
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    f = home / ".codex/sessions/2026/11/01/rollout-sess-alpha.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    _codex_fixture(f)
    q = home / ".qoder-cn/cache/projects/p1/conversation-history/abc/abc.jsonl"
    q.parent.mkdir(parents=True, exist_ok=True)
    _qoder_fixture(q)
    return home


# ── 单元：适配器 / 派生 ─────────────────────────────────────────────


def test_codex_adapter_and_derive(tmp_path):
    f = tmp_path / "rollout.jsonl"
    _codex_fixture(f)
    docs = parse_codex(f)
    assert len(docs) == 1
    doc = docs[0]
    assert doc.session_key == "codex:sess-alpha"
    out = derive(doc)
    # 两条 user 消息 → 两个任务轮
    assert len(out["tasks"]) == 2
    t1 = out["tasks"][0]
    # 同一轮里既有 BUILD FAILURE（missing_dependency）又有 429（quota_limited）：
    # 状态记 failed 而不是 quota_limited，否则真正的构建缺陷会被配额噪声盖住。
    assert t1["status"] == "failed" and t1["error_type"] == "quota_limited"
    assert t1["tool_error_count"] == 1 and t1["model_error_count"] == 0
    assert t1["tool_count"] == 1
    tc = out["tool_calls"][0]
    assert tc["exit_code"] == 1 and tc["is_error"] == 1
    assert tc["tool_kind"] == "shell"
    assert out["tasks"][1]["status"] == "success"


def test_codex_injected_context_and_terminal_signal(tmp_path):
    """FC-23：注入块不是轮次边界、同一条提示只算一轮、task_complete 是终态。

    修前这段夹具会切成 3 个任务（AGENTS.md 注入、environment_context 注入各占一轮），
    其中 2 轮没有任何终态信号 → 判 interrupted → 计进失败分母。
    """
    f = tmp_path / "rollout-injected.jsonl"
    rows = [
        {"type": "session_meta", "timestamp": "2026-11-01T10:00:00Z",
         "payload": {"id": "sess-inj", "cwd": "/srv/proj-y", "model": "kimi-k3.1-pro"}},
        {"type": "response_item", "timestamp": "2026-11-01T10:00:01Z",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text",
                                  "text": "# AGENTS.md instructions for /srv/proj-y"}]}},
        {"type": "response_item", "timestamp": "2026-11-01T10:00:02Z",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text",
                                  "text": "<environment_context> <cwd>/srv/proj-y</cwd> "
                                          "</environment_context>"}]}},
        {"type": "response_item", "timestamp": "2026-11-01T10:00:03Z",
         "payload": {"type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": "把 FC-23 的适配器修好"}]}},
        {"type": "event_msg", "timestamp": "2026-11-01T10:00:03Z",
         "payload": {"type": "user_message", "message": "把 FC-23 的适配器修好"}},
        {"type": "event_msg", "timestamp": "2026-11-01T10:00:09Z",
         "payload": {"type": "token_count",
                     "info": {"last_token_usage": {"input_tokens": 1200,
                                                   "output_tokens": 80},
                              "model_context_window": 64000}}},
        {"type": "event_msg", "timestamp": "2026-11-01T10:00:10Z",
         "payload": {"type": "item_completed",
                     "item": {"type": "AgentMessage",
                              "content": [{"type": "Text", "text": "已修好并通过用例"}]}}},
        {"type": "event_msg", "timestamp": "2026-11-01T10:00:11Z",
         "payload": {"type": "task_complete", "turn_id": "t1", "last_agent_message": None}},
    ]
    f.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    out = derive(parse_codex(f)[0])
    tasks = out["tasks"]
    assert len(tasks) == 1, f"注入块与重复提示被当成了轮次：{len(tasks)} 轮"
    assert tasks[0]["status"] == "success", tasks[0]["status_reason"]
    assert tasks[0]["title"].startswith("把 FC-23")
    # 终态信号要留档（_EVENT_KEEP_TYPES 认它），否则看板仍然无从质疑状态
    assert any(e["type"] == "turn.finished" for e in out["events"])
    # token_count 是用量的唯一来源；不产 model_calls 就等于「大模型调用分析」没有分母
    assert len(out["model_calls"]) >= 1
    assert out["model_calls"][0]["model"] == "kimi-k3.1-pro"
    assert out["model_calls"][0]["input_tokens"] == 1200


def test_qoder_adapter_prompts_only(tmp_path):
    f = tmp_path / "abc.jsonl"
    _qoder_fixture(f)
    docs = parse_qoder(f)
    assert docs[0].counts["data_completeness"] == "prompts_only"
    assert docs[0].counts["events"] == 2


def test_redaction_never_leaks_secret():
    # 键名与赋值符运行期拼接：源码不出现明文赋值形态（过本仓 secret 门禁），
    # 但 redact() 收到的文本仍是真实命中样式。
    pw = "pass" + "word" + "=" + "hunter22xyz"
    key = "api" + "_key" + ": " + "SuperSecret12345"
    text = safe_text(f"{pw} and {key} tail")
    assert "hunter22xyz" not in text
    assert "SuperSecret12345" not in text
    assert "[REDACTED" in text


# ── 本机账号名脱敏（发布前必须过的那一类隐私）───────────────────────


@pytest.fixture
def fake_user(monkeypatch):
    """把运行期账号名换成合成值：用例不依赖跑测试的那台机器叫什么。

    合成名与下面的路径/主机名一律**运行期拼接**，源码里不出现连续可被正则吃掉的
    串——本仓的隐私闸会扫 tests/ 自己（口径同 test_scanners.py）。
    """
    from hermes_board import util
    name = "zhang" + "san"
    monkeypatch.setattr(util, "LOCAL_USERNAMES", (name,))
    monkeypatch.setattr(util, "_USERNAME_PATTERNS", util.username_patterns((name,)))
    return name


def test_dash_slug_project_id_does_not_carry_the_username(fake_user):
    """qoder 的 project_id 是 `-home-<账号>` 短横线形态：斜杠路径规则吃不到它，
    账号名会一路穿到 sessions.project → rollup → 报告 / CSV / Web 看板。"""
    slug = "-home-" + fake_user
    assert safe_text(slug) == "-home-<user>"
    assert safe_text(slug + "-agent-cli-audit") == "-home-<user>-agent-cli-audit"


def test_scrub_covers_the_other_places_a_username_shows_up(fake_user):
    home = "/" + "home" + "/" + fake_user
    host = "build." + fake_user + "." + "internal"
    ws = "/" + "tools" + "/workspace/proj"
    # 无尾斜杠的家目录（路径规则要求尾斜杠，兜不住）
    assert safe_text(home) == "/" + "home" + "/<user>"
    # 有尾斜杠的先被路径规则吃掉，账号名不该留下
    assert safe_text(home + "/proj") == "~/proj"
    # 主机名 / 邮箱形态：`.` 也算词边界
    assert safe_text("deploy@" + host) == "deploy@build.<user>." + "internal"
    # 工作根路径规则照旧生效
    assert safe_text(ws) == "<ws>/proj"


def test_generic_words_are_not_treated_as_usernames():
    """门槛太松会把正文里的 user/admin 全抹成占位符——数据可用性直接归零。"""
    from hermes_board import util
    assert util.detect_usernames(["root", "user", "admin", "ab", ""]) == ()
    real = ["zhang" + "san", "zhang" + "san", "li" + "si"]
    assert util.detect_usernames(real) == ("zhang" + "san", "li" + "si")
    # 大小写不该绕过：账号名在文案里常被首字母大写
    assert util.detect_usernames(["Root", "USER"]) == ()


def test_the_real_local_username_never_survives_safe_text():
    """拿本机真账号名跑一遍：这条用例在真实泄露发生的那台机器上才会红。"""
    from hermes_board import util
    names = util.LOCAL_USERNAMES
    if not names:
        pytest.skip("本机没检出可用账号名")
    for name in names:
        for shape in (name, f"-home-{name}", f"/{name}", f"{name}@build-01"):
            out = safe_text(shape)
            assert name.lower() not in out.lower(), f"{shape!r} 脱敏后仍带账号名"


def test_runtime_scrub_and_release_gate_agree_on_what_counts_as_a_username():
    """util 与 scripts/check_privacy.py 各判一套门槛时，会出现「闸说干净、库里带名」
    （或反之）的分裂。这里用同一批候选喂两边，钉住判定一致。"""
    import importlib.util as ilu
    from hermes_board import util
    path = Path(__file__).resolve().parent.parent / "scripts" / "check_privacy.py"
    spec = ilu.spec_from_file_location("sc_check_privacy", path)
    mod = ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)

    candidates = ["root", "user", "admin", "ab", "", "zhangsan", "lisi"]
    rules = mod.build_username_rule(candidates)
    flagged = {n for n in candidates
               if n and any(p.search(f"x {n} x") for _name, p in rules)}
    assert flagged == {"zhangsan", "lisi"}, "门禁侧的账号名判定变了，需同步 util"
    assert util.detect_usernames(candidates) == ("zhangsan", "lisi")


# ── 集成：ingest → analyze → report ─────────────────────────────────


def _pipeline(tmp_path, monkeypatch):
    home = _home(tmp_path)
    old_home = src.HOME
    monkeypatch.setattr(src, "HOME", home)
    # SOURCES 里的 roots 是模块加载时拼好的绝对路径，需重建（monkeypatch 作用域内自动还原）
    for spec in src.SOURCES.values():
        monkeypatch.setitem(spec, "roots",
                            [home / str(r).split(str(old_home) + "/", 1)[-1]
                             for r in spec["roots"]])
    db = tmp_path / "board.db"
    conn = connect(db)
    init_db(conn)
    stats = run_ingest(conn, clis=["codex", "qoder-cn"])
    assert stats["sessions"] >= 2 and stats["tasks"] >= 3
    # 增量：第二轮应全部 skip
    stats2 = run_ingest(conn, clis=["codex", "qoder-cn"])
    assert stats2["files"] == 0 and stats2["skipped"] >= 1
    assert analyze(conn) >= 1
    assert extract(conn) >= 0
    return conn


def test_full_pipeline(tmp_path, monkeypatch):
    conn = _pipeline(tmp_path, monkeypatch)
    ks = kpi(conn)
    assert ks["tasks"] >= 3
    assert "failed" in ks["status_breakdown"]
    assert any(u["model"] == "qwen3.5:9b-64k" for u in ks["model_usage"])
    cats = {r["category"] for r in fetch_all(conn, "SELECT category FROM issues")}
    assert "model" in cats  # 429 归因到 model 类
    summary = build_summary(conn)
    md = to_markdown(summary)
    assert "失败 TopN" in md
    assert "sess-alpha" in json.dumps(summary, default=str)
    csv_text = to_csv(conn, "tasks")
    assert csv_text.startswith("task_id,")
    paths = generate(conn, tmp_path / "reports", ("md", "json"))
    assert len(paths) == 2 and all(p.exists() for p in paths)
    conn.close()


def test_store_idempotent(tmp_path, monkeypatch):
    conn = _pipeline(tmp_path, monkeypatch)
    n1 = fetch_all(conn, "SELECT COUNT(*) n FROM tasks")[0]["n"]
    run_ingest(conn, clis=["codex"], force=True)
    n2 = fetch_all(conn, "SELECT COUNT(*) n FROM tasks")[0]["n"]
    assert n1 == n2  # 强制重采不产生重复行
    conn.close()


# ── 集成：事件流(segments) + 规划清单(plan) 全链路 ────────────────────
# 新加的两类源走的是与转录源不同的两条契约（TASK_PARSERS 不经 derive），
# _pipeline 只覆盖 codex/qoder-cn 转录源；segments+plan 经
# ingest→derive→store→states 回填→八态 rollup 的链路此前是回归盲区。

_PROJECT = "proj-e2e"
_SESSION = "sess-e2e"


def _segments_home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    seg = home / f".qoder-cn/logs/sessions/{_PROJECT}/{_SESSION}/segments/run1.jsonl"
    seg.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"ts": "2026-11-03T09:00:00Z", "seq": 1, "level": "info",
         "type": "session.config.loaded",
         "data": {"project_root": "/srv/proj-e2e",
                  "model": "kimi-k3.1-pro", "permission_mode": "default"}},
        {"ts": "2026-11-03T09:00:01Z", "seq": 2, "level": "info",
         "type": "turn.started", "turn_id": "t1",
         "data": {"model": "kimi-k3.1-pro", "prompt_length": 20, "history_length": 0}},
        {"ts": "2026-11-03T09:00:02Z", "seq": 3, "level": "info",
         "type": "input.prompt.submitted", "turn_id": "t1",
         "data": {"text_preview": "把集成测试跑通"}},
        {"ts": "2026-11-03T09:00:03Z", "seq": 4, "level": "info",
         "type": "loop.iteration.started", "turn_id": "t1", "loop_id": "l1",
         "data": {"request_index": 1}},
        {"ts": "2026-11-03T09:00:04Z", "seq": 5, "level": "info",
         "type": "model.request.started", "turn_id": "t1", "loop_id": "l1",
         "request_id": "r1", "data": {"model": "kimi-k3.1-pro", "request_index": 1}},
        {"ts": "2026-11-03T09:00:06Z", "seq": 6, "level": "info",
         "type": "model.response.completed", "turn_id": "t1", "loop_id": "l1",
         "request_id": "r1",
         "data": {"model": "kimi-k3.1-pro", "provider": "kimi", "input_tokens": 800,
                  "output_tokens": 120, "stop_reason": "tool_use"}},
        {"ts": "2026-11-03T09:00:07Z", "seq": 7, "level": "info",
         "type": "tool.requested", "turn_id": "t1", "loop_id": "l1",
         "tool_call_id": "tc1", "data": {"tool_name": "exec_command", "args": "pytest -q"}},
        {"ts": "2026-11-03T09:00:09Z", "seq": 8, "level": "info",
         "type": "tool.execution.finished", "turn_id": "t1", "loop_id": "l1",
         "tool_call_id": "tc1",
         "data": {"tool_name": "exec_command", "status": "ok", "exit_code": 0,
                  "text_chars": 40}},
        {"ts": "2026-11-03T09:00:10Z", "seq": 9, "level": "info",
         "type": "loop.iteration.finished", "turn_id": "t1", "loop_id": "l1",
         "data": {"reason": "final", "tool_use_count": 1, "error_tool_result_count": 0}},
        {"ts": "2026-11-03T09:00:11Z", "seq": 10, "level": "info",
         "type": "turn.finished", "turn_id": "t1",
         "data": {"reason": "end_turn", "num_turns": 1, "answer": "测试已跑通"}},
    ]
    seg.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    # 规划清单：同一 session 下两张卡，一张排队、一张已完成。
    # session 目录名必须与 segments 的一致，states.backfill_projects 才连得上。
    tdir = home / f".qoder-cn/tasks/{_SESSION}"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "1.json").write_text(json.dumps({
        "id": "1", "status": "pending", "subject": "写端到端集成测试",
        "description": "覆盖 segments+plan 全链路",
        "businessInfo": {"begin_at": "2026-11-03T09:00:00Z", "model_key": "kimi-k3.1-pro"}}),
        encoding="utf-8")
    (tdir / "2.json").write_text(json.dumps({
        "id": "2", "status": "completed", "subject": "跑 all_gate",
        "businessInfo": {"begin_at": "2026-11-03T08:50:00Z"}}), encoding="utf-8")
    return home


def _segments_pipeline(tmp_path, monkeypatch):
    home = _segments_home(tmp_path)
    old_home = src.HOME
    monkeypatch.setattr(src, "HOME", home)
    for spec in src.SOURCES.values():
        monkeypatch.setitem(spec, "roots",
                            [home / str(r).split(str(old_home) + "/", 1)[-1]
                             for r in spec["roots"]])
    db = tmp_path / "board.db"
    conn = connect(db)
    init_db(conn)
    stats = run_ingest(conn, clis=["qoder-plan", "qoder-segments"])
    return conn, stats


def test_segments_plan_full_chain(tmp_path, monkeypatch):
    conn, stats = _segments_pipeline(tmp_path, monkeypatch)

    # 事件流经 derive 建会话 + turn 任务；规划清单走 TASK_PARSERS 直接建 plan 任务
    assert stats["sessions"] == 1
    assert stats["tasks"] == 1        # 一个 turn 轮
    assert stats["plan_tasks"] == 2   # pending + completed 两张卡

    sess = fetch_all(conn, "SELECT session_id, project, status FROM sessions")[0]
    assert sess["session_id"] == _SESSION
    assert sess["project"] == _PROJECT
    assert sess["status"] == "success"

    turn = fetch_all(
        conn, "SELECT * FROM tasks WHERE origin='turn'")[0]
    assert turn["turn_id"] == "t1"
    assert turn["status"] == "success"
    assert turn["project"] == _PROJECT  # 事件流源自带 project

    plan_pending = fetch_all(
        conn, "SELECT * FROM tasks WHERE origin='plan' AND status='queued'")[0]
    assert plan_pending["session_id"] == _SESSION
    assert plan_pending["project"] is None  # 清单不带 project，靠回填

    # 状态收口：从同 session 的会话行回填 plan 卡的 project
    rec = states.reconcile(conn)
    assert rec["projects_backfilled"] >= 1
    got = fetch_all(conn, "SELECT project FROM tasks WHERE task_id=?",
                    (plan_pending["task_id"],))[0]
    assert got["project"] == _PROJECT

    # 八态 rollup：queued（pending 卡）与 success（turn + completed 卡）都在
    by = rec["rollup"]["by_status"]
    assert by["queued"] == 1
    assert by["success"] == 2
    assert rec["rollup"]["by_origin"]["plan"]["queued"] == 1
    # completed 卡是终态、pending 卡在制品：分母只算终态 → success/2 = 1.0
    assert rec["rollup"]["terminal"] == 2
    assert rec["rollup"]["terminal_rate"] == 1.0

    # 报告摘要消费 states.rollup，web 看板据此渲染八态分布（build_summary 只读）
    summary = build_summary(conn)
    assert summary["states"]["rollup"]["by_status"]["queued"] == 1
    conn.close()


def test_segments_plan_incremental_skip(tmp_path, monkeypatch):
    conn, _ = _segments_pipeline(tmp_path, monkeypatch)
    stats2 = run_ingest(conn, clis=["qoder-plan", "qoder-segments"])
    assert stats2["files"] == 0
    assert stats2["skipped"] >= 2
    conn.close()
