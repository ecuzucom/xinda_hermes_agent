"""一键修复脚本 kanban_stuck_repair.py 的归因与安全边界用例。

边界
    tmp_path 里造假 HERMES_HOME（板库 + gateway.pid/心跳/state）与桩 hermes；
    不碰真实看板、不写 data/logs，也不依赖 ~/.hermes。
钉住的不变式
    * 基础设施崩溃型 gave_up 且饿着 todo 孩子的头卡 → unblock（放链）；
    * 协议违规默认只列 NEEDS_HUMAN，显式开关才重派；
    * needs_input/capability 与无崩溃事件可归因的 blocked 永不代裁；
    * 过期 claim → reclaim；dry-run 与无孩子卡都不动 CLI；
    * 网关不在 → 诊断并 rc=1，不代裁重启。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import time

import pytest

HUB = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
REPAIR = os.path.join(HUB, "scripts", "kanban_stuck_repair.py")


def _load():
    spec = importlib.util.spec_from_file_location("repair_under_test", REPAIR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TASKS_SCHEMA = """
create table tasks (
    id TEXT PRIMARY KEY, title TEXT, body TEXT, assignee TEXT,
    status TEXT NOT NULL, priority INTEGER DEFAULT 0,
    created_at INTEGER, started_at INTEGER, completed_at INTEGER,
    claim_lock TEXT, claim_expires INTEGER, worker_pid INTEGER,
    consecutive_failures INTEGER DEFAULT 0,
    block_kind TEXT, block_recurrences INTEGER DEFAULT 0
);
create table task_links (parent_id TEXT, child_id TEXT, PRIMARY KEY(parent_id, child_id));
create table task_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT,
    payload TEXT, created_at INTEGER
);
"""


def _fake_home(tmp_path, with_gateway=True):
    home = tmp_path / "hermes"
    board_dir = home / "kanban" / "boards" / "b1"
    board_dir.mkdir(parents=True)
    db = board_dir / "kanban.db"
    conn = sqlite3.connect(db)
    conn.executescript(TASKS_SCHEMA)
    conn.commit()
    conn.close()
    if with_gateway:
        (home / "state").mkdir(exist_ok=True)
        (home / "state" / "gateway.heartbeat").write_text(str(time.time()))
        (home / "gateway.pid").write_text(json.dumps(
            {"pid": os.getpid(), "kind": "hermes-gateway"}))
        (home / "gateway_state.json").write_text(json.dumps(
            {"platforms": {"feishu": {"state": "connected"}},
             "served_profiles": ["default", "engineer", "documenter",
                                 "coordinator", "architect"]}))
    return home, db


def _stub_hermes(tmp_path):
    log = tmp_path / "stub_calls.log"
    stub = tmp_path / "fake-hermes"
    stub.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{log}"\n'
        "exit 0\n"
    )
    stub.chmod(0o755)
    return stub, log


def _add(db, task_id, status, **kw):
    conn = sqlite3.connect(db)
    cols = {"id": task_id, "status": status, "created_at": 1,
            "title": kw.pop("title", f"card {task_id}")}
    cols.update(kw)
    keys = ", ".join(cols)
    marks = ", ".join("?" * len(cols))
    conn.execute(f"insert into tasks ({keys}) values ({marks})", tuple(cols.values()))
    conn.commit()
    conn.close()


def _event(db, task_id, kind, payload):
    conn = sqlite3.connect(db)
    conn.execute("insert into task_events (task_id, kind, payload, created_at)"
                 " values (?,?,?,?)", (task_id, kind, json.dumps(payload), int(time.time())))
    conn.commit()
    conn.close()


def _link(db, parent, child):
    conn = sqlite3.connect(db)
    conn.execute("insert into task_links values (?,?)", (parent, child))
    conn.commit()
    conn.close()


def _calls(log):
    if not os.path.exists(log):
        return []
    return [ln.strip() for ln in open(log, encoding="utf-8") if ln.strip()]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    home, db = _fake_home(tmp_path)
    stub, log = _stub_hermes(tmp_path)
    audit = tmp_path / "audit.jsonl"
    lock = tmp_path / "repair.lock"
    monkeypatch.setenv("INSP_HERMES_BIN", str(stub))
    args = ["--hermes-home", str(home), "--audit", str(audit), "--lock", str(lock)]
    return {"home": home, "db": db, "log": log, "audit": audit, "args": args}


INFRA_ERROR = ("pid 1470810 exited with code 1 Worker's last output:"
               " Kanban owner refused: Gateway connection failed; no local fallback")


def test_infra_crash_head_unblocked(env):
    """崩溃型 gave_up 头卡饿住 todo 孩子 → 调 unblock，退出 0，审计落 applied。"""
    _add(env["db"], "t_dead", "blocked", assignee="documenter",
         consecutive_failures=2)
    _add(env["db"], "t_child", "todo")
    _link(env["db"], "t_dead", "t_child")
    _event(env["db"], "t_dead", "gave_up",
           {"failures": 2, "effective_limit": 2, "error": INFRA_ERROR,
            "trigger_outcome": "crashed"})
    rc = _load().main(env["args"])
    assert rc == 0
    calls = _calls(env["log"])
    assert len(calls) == 1 and "unblock t_dead" in calls[0]
    audit = [json.loads(ln) for ln in open(env["audit"], encoding="utf-8")]
    assert any(r["action"] == "applied" and r["task"] == "t_dead" for r in audit)


def test_protocol_violation_needs_human_by_default(env):
    _add(env["db"], "t_pv", "blocked")
    _add(env["db"], "t_child", "todo")
    _link(env["db"], "t_pv", "t_child")
    _event(env["db"], "t_pv", "gave_up",
           {"failures": 2, "effective_limit": 2,
            "error": "worker exited cleanly (rc=0) without kanban_complete,"
                     " kanban_block or kanban_request_review — protocol violation"})
    rc = _load().main(env["args"])
    assert rc == 0
    assert _calls(env["log"]) == []


def test_protocol_violation_opt_in_retries(env):
    _add(env["db"], "t_pv", "blocked")
    _add(env["db"], "t_child", "todo")
    _link(env["db"], "t_pv", "t_child")
    _event(env["db"], "t_pv", "gave_up",
           {"error": "without kanban_complete — protocol violation", "exit_code": 0})
    rc = _load().main(env["args"] + ["--retry-protocol-violations"])
    assert rc == 0
    assert len(_calls(env["log"])) == 1
    assert "unblock t_pv" in _calls(env["log"])[0]


def test_human_block_kind_never_touched(env):
    _add(env["db"], "t_human", "blocked", block_kind="needs_input")
    _add(env["db"], "t_child", "todo")
    _link(env["db"], "t_human", "t_child")
    _event(env["db"], "t_human", "gave_up", {"error": INFRA_ERROR})
    rc = _load().main(env["args"])
    assert rc == 0
    assert _calls(env["log"]) == []


def test_blocked_without_starved_children_ignored(env):
    _add(env["db"], "t_lone", "blocked")
    _event(env["db"], "t_lone", "gave_up", {"error": INFRA_ERROR})
    rc = _load().main(env["args"])
    assert rc == 0
    assert _calls(env["log"]) == []


def test_stale_claim_reclaimed(env):
    _add(env["db"], "t_run", "running", claim_lock="host:123",
         claim_expires=int(time.time()) - 60, worker_pid=999999)
    rc = _load().main(env["args"])
    assert rc == 0
    assert len(_calls(env["log"])) == 1
    assert "reclaim t_run" in _calls(env["log"])[0]


def test_dry_run_changes_nothing(env):
    _add(env["db"], "t_dead", "blocked")
    _add(env["db"], "t_child", "todo")
    _link(env["db"], "t_dead", "t_child")
    _event(env["db"], "t_dead", "gave_up", {"error": INFRA_ERROR,
                                            "trigger_outcome": "crashed"})
    rc = _load().main(env["args"] + ["--dry-run", "--json"])
    assert rc == 0
    assert _calls(env["log"]) == []
    rows = [json.loads(ln) for ln in open(env["audit"], encoding="utf-8")]
    assert any(r["action"] == "dry_run" for r in rows)


def test_gateway_down_reports_failure(tmp_path, monkeypatch):
    home, db = _fake_home(tmp_path)
    (home / "gateway.pid").write_text(json.dumps({"pid": 2147483646}))
    stub, log = _stub_hermes(tmp_path)
    monkeypatch.setenv("INSP_HERMES_BIN", str(stub))
    rc = _load().main(["--hermes-home", str(home),
                       "--audit", str(tmp_path / "a.jsonl"),
                       "--lock", str(tmp_path / "l.lock")])
    assert rc == 1
    assert _calls(log) == []


def test_gateway_pid_plain_int_still_parsed(tmp_path, monkeypatch, capsys):
    """旧版纯数字 pid 文件也要认——回归：格式解析曾把活网关判死。"""
    home, db = _fake_home(tmp_path)
    (home / "gateway.pid").write_text(f"{os.getpid()}\n")
    stub, _log = _stub_hermes(tmp_path)
    monkeypatch.setenv("INSP_HERMES_BIN", str(stub))
    rc = _load().main(["--hermes-home", str(home),
                       "--audit", str(tmp_path / "a.jsonl"),
                       "--lock", str(tmp_path / "l.lock")])
    assert rc == 0


def test_manual_silent_block_needs_human(env):
    """blocked 但无任何留痕事件（人工直接改库）→ 归因不了，不代裁。"""
    _add(env["db"], "t_sql", "blocked", assignee="engineer")
    _add(env["db"], "t_child", "todo", assignee="engineer")
    _link(env["db"], "t_sql", "t_child")
    rc = _load().main(env["args"] + ["--json"])
    assert rc == 0
    assert _calls(env["log"]) == []
    rows = [json.loads(ln) for ln in open(env["audit"], encoding="utf-8")]
    summary = [r for r in rows if r["action"] == "summary"]
    assert summary and summary[-1]["needs_verification"] == 1


def test_orphan_assignee_reported_not_repaired(env):
    """todo 卡派给了不存在的 profile → 队列静默饿死，只报 NEEDS_HUMAN。"""
    _add(env["db"], "t_orph", "todo", assignee="tester-a",
         created_at=int(time.time()) - 3600)
    rc = _load().main(env["args"])
    assert rc == 0
    assert _calls(env["log"]) == []


def test_valid_assignee_not_flagged(env):
    _add(env["db"], "t_ok", "todo", assignee="engineer",
         created_at=int(time.time()) - 3600)
    rc = _load().main(env["args"])
    assert rc == 0
    assert _calls(env["log"]) == []
