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
