"""只读 Web 层测试：connect_readonly 拒写 + server 只 GET + 任务证据四链 + 前端信息架构。

覆盖需求「看板只读、不改原始记录」与「明确状态收口」在服务层的落地：
1. store.connect_readonly：库不存在 → FileNotFoundError 且不创建；已存在 → INSERT
   抛 OperationalError（mode=ro），保证任何观察路径都不可能污染事实库。
2. server：写方法（POST/PUT/PATCH/DELETE）一律 405；serve 不建缺失库；每个 API
   组合过滤口径一致；/api/task 返回 task/tool_calls/model_calls/events 四条有序证据，
   缺 id 时 404；异常响应不泄露路径或 SQL。
3. 前端单页（展示层在 hermes_board/web.py）：含九态（图标+文字+纹理三通道）与新增
   筛选器（模型/工具/类型/profile/项目/until）、失败原因列、异常区、统筹卡区；用
   data-task-id + addEventListener，不用内联 onclick 拼接任务 ID；中文态名由
   `/api/filters` 从 errors.py 下发，HTML 里不许出现第二份（真源唯一）；FC-31 的
   「失败率与无依据条数同屏」与 FC-36 的「attempt/总龄两张时钟不并列」都有断言钉住。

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

from hermes_board import errors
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


def test_rejected_write_with_body_does_not_poison_the_connection(httpd):
    """keep-alive 下的只读拒绝必须把请求体吞掉。

    服务端从 HTTP/1.0 换成 1.1（复用连接）后，405 之前不读 body 就会让那段字节
    被下一个请求当成请求行——症状是「刷新一次正常，第二次随机挂住」，而写方法
    被拒这件事本身依然成立，很容易误判成前端 bug。
    """
    host, port = httpd.server_address
    c = http.client.HTTPConnection(host, port, timeout=5)
    c.request("POST", "/api/tasks", body=b'{"do":"something"}',
              headers={"Content-Type": "application/json"})
    r = c.getresponse()
    r.read()
    assert r.status == 405
    c.request("GET", "/api/tasks")                 # 同一条连接上的第二个请求
    r2 = c.getresponse()
    body2 = r2.read().decode("utf-8")
    c.close()
    assert r2.status == 200, "405 的残留请求体污染了复用连接"
    assert json.loads(body2)


def test_index_html_loads_data_on_first_paint():
    """首屏必须当场取数，不能只挂 30s 定时器（2026-11-06 实测空板 33 秒）。

    判据是顺序：`await load()` 出现在 `setInterval` 之前。只查「有没有 load()」
    挡不住把两者写反的下一次改动。
    """
    init = INDEX_HTML.split('document.addEventListener(\'DOMContentLoaded\'', 1)[1]
    assert "await load()" in init
    assert init.index("await load()") < init.index("setInterval"), \
        "首次取数排在定时器之后 = 第一次打开要等一个轮询周期才有数据"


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
    # 九态在界面上的承载形式是「状态键 + 图标 + 纹理」三通道（WCAG 1.4.1：状态
    # 不只靠颜色）；中文标签不在 HTML 里，见 test_state_labels_have_one_truth_source
    for st in errors.TASK_STATUSES:
        assert st in html, f"九态的 {st} 在看板上不可见"
    assert "ST_ICON" in html and "data-st=" in html        # 图标 + 纹理两条非颜色通道
    for control in ("fCli", "fStatus", "fModel", "fTool", "fTaskType", "fPromptProfile",
                    "fProject", "fUntil"):
        assert f'id="{control}"' in html
    # 证据 drawer 用 data-task-id + addEventListener，不用内联 onclick 拼任务 ID
    assert "onclick=\"rowClick" not in html
    assert "data-task-id" in html
    assert "addEventListener" in html


def test_state_labels_have_one_truth_source(httpd):
    """中文态名只有 `errors.py` 一份真源，界面不许硬编码第二份。

    反向判据也要成立：HTML 里出现任何一条态名中文，就等于给 Web 单开了一套标签，
    CLI 与 Web 会在同一次改动后说两种话（HC-02 同族）。
    """
    _, body = _req(httpd, "GET", "/api/filters")
    labels = json.loads(body)["labels"]
    assert set(errors.TASK_STATUSES) <= set(labels["status"])  # 另含 unknown 兜底
    assert labels["status"]["denied"] == "被拒绝"
    assert set(labels["kind"]) == {k for k, _ in errors.ERROR_KINDS}
    # 细类→七类问题域的映射也在同一次下发里，且域必须落在界面认识的取值内
    from hermes_board.web import LABELS as WEB_LABELS
    assert set(labels["kind_category"]) <= set(labels["kind"])
    assert set(labels["kind_category"].values()) <= set(WEB_LABELS["category"])
    # 反向判据：态名里挑「不会被自然语言误伤」的四条做硬编码检查——出现即说明
    # 前端自己抄了一份标签表（成功/失败这类常用词没法这样查，故意不查）。
    for label in ("被拒绝", "配额受限", "等待人工确认", "排队中"):
        assert label in labels["status"].values()
        assert label not in INDEX_HTML, f"态名「{label}」被硬编码进前端了"


def test_run_outcome_labels_also_come_from_the_api(httpd):
    """「运行事实」那一层的中文标签同样只有一份：走 /api/filters，前端不许自抄。

    动机是 2026-11-06 的实测：15 张闭环卡里 5 张 status=archived 而最后一次
    task_runs.outcome 是 timed_out/crashed/reclaimed。界面若把 archived 一律译成
    「已归档」就看不出这批只是收档、不是产出，所以 outcome 必须与 status 并列可见，
    且它的取值集合要跟 kanban.RUN_SUCCESS 那条判据对齐。
    """
    from hermes_board import kanban
    _, body = _req(httpd, "GET", "/api/filters")
    outcomes = json.loads(body)["labels"]["run_outcome"]
    assert kanban.RUN_SUCCESS in outcomes                     # 唯一算跑完的那档
    assert {"timed_out", "crashed", "reclaimed"} <= set(outcomes)  # 实测踩到的三档失败
    assert outcomes[kanban.RUN_SUCCESS] == "跑完"
    for label in ("被回收", "起进程失败"):                     # 不会被自然语言误伤的词
        assert label in outcomes.values()
        assert label not in INDEX_HTML, f"outcome 标签「{label}」被硬编码进前端了"
    # 声明与事实两张口径都要在界面上出现
    assert "closed_unfinished" in INDEX_HTML and "last_run_outcome" in INDEX_HTML
    assert "归档≠完成" in INDEX_HTML


def test_index_html_keeps_the_two_clocks_apart():
    """统筹卡的预算条只认 attempt 时钟，总龄必须另起一层（FC-36）。

    运行时 `enforce_max_runtime` 用 `COALESCE(task_runs.started_at, tasks.started_at)`
    比预算；把总龄和预算并列写，就是邀请读表人 kill 一张还在预算内的健康卡。
    """
    html = INDEX_HTML
    assert "attempt_elapsed_seconds" in html and "total_elapsed_seconds" in html
    assert 'data-st="' in html                               # 纹理通道（排队/配额受限）
    # 总龄单独一行（class="total"），不许出现在预算条的同一读数里
    assert 'class="total">总龄' in html
    assert "attempt_clock" in html                           # 读不到时钟要如实交代来源


def test_index_html_shows_failure_basis_next_to_rate():
    """FC-31 裁定 B 的界面形态：失败率与「其中几条说不清依据」必须同屏。"""
    html = INDEX_HTML
    assert "failures_without_basis" in html
    assert "待核对依据" in html and "分母" in html


def test_index_html_surfaces_kanban_and_strategy():
    """`/api/kanban`、`strategy`、`failure_trend` 三个已有出口不能再只停在 API 里。"""
    html = INDEX_HTML
    for endpoint in ("/api/kanban", "/api/filters", "/api/session"):
        assert endpoint in html
    assert "分派归属" in html and "creator_task_id" in html   # 归属通道如实标注
    for panel in ('data-panel="kanban"', 'data-panel="insights"', 'data-panel="anomalies"'):
        assert panel in html
    assert "S.pageSize" in html and "aria-sort" in html       # 排序/分页是真做的不是文案


# ── serve 不创建缺失库 ──────────────────────────────────────────────


def test_serve_does_not_create_missing_db(tmp_path):
    p = tmp_path / "never.db"
    with pytest.raises(FileNotFoundError):
        serve(p, host="127.0.0.1", port=0)
    assert not p.exists()
