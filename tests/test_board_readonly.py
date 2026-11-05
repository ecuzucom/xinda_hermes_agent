"""只读 Web 层测试：connect_readonly 拒写 + server 只 GET + 任务证据四链 + 前端信息架构。

覆盖需求「看板只读、不改原始记录」与「明确状态收口」在服务层的落地：
1. store.connect_readonly：库不存在 → FileNotFoundError 且不创建；已存在 → INSERT
   抛 OperationalError（mode=ro），保证任何观察路径都不可能污染事实库。
2. server：写方法（POST/PUT/PATCH/DELETE）一律 405；serve 不建缺失库；每个 API
   组合过滤口径一致；/api/task 返回 task/tool_calls/model_calls/events 四条有序证据，
   缺 id 时 404；异常响应不泄露路径或 SQL。
3. 前端单页：含九态（含被拒绝）与新增筛选器（模型/工具/类型/profile/项目/until）、
   失败原因列、异常区；用 data-task-id + addEventListener，不用内联 onclick 拼接任务 ID。

跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_board_readonly.py -q
"""
from __future__ import annotations

import http.client
import json
import sqlite3
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board.server import INDEX_HTML, make_handler, serve
from hermes_board.store import (connect, connect_readonly, init_db, upsert,
                                upsert_task, upsert_tool_call, upsert_model_call)

ANOMALY_KEYS = {"recurring_failures", "repeat_waste", "stalled_queue",
                "stale_active", "model_retry", "nonconvergence", "slow_outliers"}


# ── 只读连接：绝不写、绝不建 ────────────────────────────────────────


def test_connect_readonly_rejects_insert(tmp_path):
    p = tmp_path / "board.db"
    w = connect(p)
    init_db(w)
    upsert_task(w, {"task_id": "t1", "cli": "c", "status": "success"})
    w.commit()
    w.close()

    ro = connect_readonly(p)
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("INSERT INTO tasks (task_id, cli, status) VALUES ('x','y','success')")
    ro.close()


def test_connect_readonly_missing_does_not_create(tmp_path):
    p = tmp_path / "absent.db"
    with pytest.raises(FileNotFoundError):
        connect_readonly(p)
    assert not p.exists(), "connect_readonly 不得顺手创建库文件"


# ── HTTP 夹具：起一个只读 server，跑真实 localhost 请求 ──────────────


def _seed_db(path):
    conn = connect(path)
    init_db(conn)
    upsert_task(conn, {"task_id": "t1", "cli": "alpha", "status": "failed",
                       "error_type": "tool_execution_error", "task_type": "fix",
                       "session_key": "s1", "started_at": "2026-11-01T10:00:00",
                       "duration_ms": 5000})
    upsert_tool_call(conn, {"call_id": "t1:c1", "task_id": "t1", "cli": "alpha",
                            "tool_name": "Bash", "tool_kind": "shell", "is_error": 1,
                            "error_type": "tool_execution_error", "ts": "2026-11-01T10:00:01"})
    upsert_model_call(conn, {"call_id": "t1:m0", "task_id": "t1", "cli": "alpha",
                             "model": "qwen", "attempt": 3, "error_type": "transport_error",
                             "ts": "2026-11-01T10:00:02"})
    upsert(conn, "events", {"event_key": "t1:e1", "task_id": "t1", "cli": "alpha",
                            "type": "turn.finished", "ts": "2026-11-01T10:00:03"})
    upsert_task(conn, {"task_id": "t2", "cli": "beta", "status": "success",
                       "task_type": "test", "session_key": "s2",
                       "started_at": "2026-11-02T10:00:00", "duration_ms": 1000})
    conn.commit()
    conn.close()


def _server(tmp_path):
    db = tmp_path / "board.db"
    _seed_db(db)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(db))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd


def _req(httpd, method, path):
    host, port = httpd.server_address
    c = http.client.HTTPConnection(host, port, timeout=5)
    c.request(method, path)
    r = c.getresponse()
    body = r.read().decode("utf-8")
    c.close()
    return r.status, body


@pytest.fixture
def httpd(tmp_path):
    srv = _server(tmp_path)
    yield srv
    srv.shutdown()


# ── 写方法一律 405 ──────────────────────────────────────────────────


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_write_methods_are_rejected(httpd, method):
    status, _ = _req(httpd, method, "/api/tasks")
    assert status == 405


# ── 任务证据四链与 404 ──────────────────────────────────────────────


def test_task_evidence_has_four_ordered_lists(httpd):
    status, body = _req(httpd, "GET", "/api/task?id=t1")
    assert status == 200
    d = json.loads(body)
    assert set(d) >= {"task", "tool_calls", "model_calls", "events"}
    assert d["task"]["task_id"] == "t1"
    assert d["tool_calls"][0]["tool_name"] == "Bash"
    assert d["model_calls"][0]["model"] == "qwen"
    assert d["events"][0]["type"] == "turn.finished"


def test_task_missing_id_is_404(httpd):
    status, body = _req(httpd, "GET", "/api/task?id=nope")
    assert status == 404
    assert "t1" not in body


# ── 组合过滤口径一致 ────────────────────────────────────────────────


def test_summary_and_tasks_share_filter_scope(httpd):
    _, sbody = _req(httpd, "GET", "/api/summary?cli=alpha")
    ks = json.loads(sbody)["kpi"]
    _, tbody = _req(httpd, "GET", "/api/tasks?cli=alpha")
    rows = json.loads(tbody)
    assert ks["tasks"] == len(rows) == 1
    assert {r["task_id"] for r in rows} == {"t1"}


def test_anomalies_returns_seven_keys(httpd):
    status, body = _req(httpd, "GET", "/api/anomalies")
    assert status == 200
    assert set(json.loads(body)) == ANOMALY_KEYS


def test_filters_surface_dimensions(httpd):
    status, body = _req(httpd, "GET", "/api/filters")
    assert status == 200
    d = json.loads(body)
    for key in ("cli", "status", "model", "tool", "task_type", "prompt_profile", "project"):
        assert key in d
    assert "alpha" in d["cli"]


def test_error_response_does_not_leak_path_or_sql(httpd):
    status, body = _req(httpd, "GET", "/api/task?id=" + "x" * 400)
    assert status in (200, 404)  # 恶意串只作为普通取值匹配零行
    assert "/tmp" not in body and "SELECT" not in body.upper()


# ── 前端信息架构：九态 + 新筛选器 + 无内联 onclick 拼接 ID ──────────


def test_index_html_has_nine_states_and_new_filters():
    html = INDEX_HTML
    assert "被拒绝" in html                       # denied 中文标签在九态里
    for control in ("fModel", "fTool", "fTaskType", "fPromptProfile",
                    "fProject", "fUntil"):
        assert f'id="{control}"' in html
    # 证据 drawer 用 data-task-id + addEventListener，不用内联 onclick 拼任务 ID
    assert "onclick=\"rowClick" not in html
    assert "data-task-id" in html
    assert "addEventListener" in html


# ── serve 不创建缺失库 ──────────────────────────────────────────────


def test_serve_does_not_create_missing_db(tmp_path):
    p = tmp_path / "never.db"
    with pytest.raises(FileNotFoundError):
        serve(p, host="127.0.0.1", port=0)
    assert not p.exists()
