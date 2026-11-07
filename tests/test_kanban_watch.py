"""统筹卡分派与执行进度的只读观察层（hermes_board.kanban）。

钉住四件事：
1. 分派归属**如实**：看板库没有结构化父子链（`task_links` 空、created 事件的
   `creator_task_id` 为 null）时，输出必须写 `attribution: time_window` 且
   `link_evidence` 给实测计数——不许把时间窗推断说成链接（HC-21/HC-22 同族：
   承诺一个坐标就得当场验坐标还在）。
2. 停滞与超预算是两条独立判据，健康卡两个都不许亮。
3. 受阻原因取自事件（blocked/gave_up/crashed/timed_out 的 payload），不只看 status。
4. 全程只读：不建库、不写库、不落 -wal/-shm；库缺失时返回 missing 事实而不是空快照骗人。

跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_kanban_watch.py -q
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import cli
from hermes_board import kanban as kb

NOW = 1_800_000_000

_TASK_COLS = ("id, title, body, assignee, status, priority, created_by, created_at, "
              "started_at, completed_at, workspace_kind, workspace_path, block_kind, "
              "max_runtime_seconds, last_heartbeat_at, current_run_id, "
              "consecutive_failures, result")


def _make_board(root: Path, slug: str = "test-board") -> Path:
    """按 hermes 看板库的真实列名建一张假板，返回 home 目录。"""
    board_dir = root / "kanban" / "boards" / slug
    board_dir.mkdir(parents=True, exist_ok=True)
    (board_dir / "board.json").write_text(
        json.dumps({"slug": slug, "name": "测试战线",
                    "default_workdir": "/srv/fake-board"}), encoding="utf-8")
    db = board_dir / "kanban.db"
    conn = sqlite3.connect(db)
    conn.execute(f"CREATE TABLE tasks ({_TASK_COLS})")
    conn.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT)")
    conn.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, "
                 "run_id INTEGER, kind TEXT, payload TEXT, created_at INTEGER)")
    conn.executemany(
        f"INSERT INTO tasks ({_TASK_COLS}) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            # 统筹卡：running，无链接证据
            ("t_orch", "统筹：拆解并派发", "body", "coordinator", "running", 0,
             "openclaw", NOW - 900, NOW - 800, None, "dir", "/tmp", None,
             3600, NOW - 30, 7, 0, None),
            # 分派卡 A：健康运行中（心跳新鲜、未超预算）
            ("t_child_a", "FC-22：入口防护", "body", "engineer", "running", 0,
             "openclaw", NOW - 700, NOW - 600, None, "dir", "/tmp", None,
             2700, NOW - 60, 8, 0, None),
            # 分派卡 B：心跳停 20 分钟 ⇒ 停滞
            ("t_child_b", "FC-16：远端 CI", "body", "engineer", "running", 0,
             "openclaw", NOW - 650, NOW - 600, None, "dir", "/tmp", None,
             5400, NOW - 1200, 9, 0, None),
            # 分派卡 C：跑超自己的预算 ⇒ 超预算（心跳仍新鲜）
            ("t_child_c", "P0-2R 只读诊断", "body", "architect", "running", 0,
             "openclaw", NOW - 620, NOW - 600, None, "dir", "/tmp", None,
             300, NOW - 60, 10, 0, None),
            # 受阻卡：原因只在 blocked 事件里
            ("t_blocked", "FC-20：lessons 路径", "body", "engineer", "blocked", 0,
             "openclaw", NOW - 500, None, None, "dir", "/tmp", "needs_input",
             1500, None, None, 0, None),
            # 收口卡：早于统筹卡开跑，不该进时间窗
            ("t_old_done", "FC-19R 重投", "body", "engineer", "done", 0,
             "openclaw", NOW - 5000, NOW - 4900, NOW - 3000, "dir", "/tmp", None,
             5400, NOW - 3000, None, 0, "已合入"),
        ])
    conn.executemany(
        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
        "VALUES (?,?,?,?,?)",
        [
            ("t_orch", None, "created", json.dumps(
                {"assignee": "coordinator", "status": "ready", "parents": [],
                 "creator_task_id": None}), NOW - 900),
            ("t_child_a", 8, "spawned", json.dumps({"pid": 1}), NOW - 600),
            ("t_child_a", 8, "heartbeat", json.dumps({"seq": 3}), NOW - 60),
            ("t_child_a", 8, "commented", json.dumps({"len": 40}), NOW - 90),
            ("t_child_b", 9, "timed_out", json.dumps(
                {"elapsed_seconds": 3633, "limit_seconds": 3600}), NOW - 1300),
            ("t_child_b", 9, "heartbeat", json.dumps({"seq": 1}), NOW - 1200),
            ("t_blocked", None, "blocked", json.dumps(
                {"reason": "串行放行闸门：单GPU单写者", "kind": "needs_input"}),
             NOW - 400),
            ("t_old_done", 3, "completed", json.dumps({"outcome": "completed"}),
             NOW - 3000),
        ])
    conn.commit()
    conn.close()
    return root


def _snapshot(home: Path, now: int = NOW, **kw):
    boards = kb.discover_boards(home)
    assert len(boards) == 1, boards
    return kb.board_snapshot(boards[0], now=now, **kw)


def test_dispatch_attribution_is_time_window_not_a_claimed_link(tmp_path):
    home = _make_board(tmp_path)
    snap = _snapshot(home)

    assert snap["status_counts"] == {"blocked": 1, "done": 1, "running": 4}
    assert len(snap["dispatches"]) == 1
    disp = snap["dispatches"][0]
    assert disp["orchestrator"]["id"] == "t_orch"
    assert disp["attribution"] == "time_window"
    # 时间窗 = 统筹卡开跑之后新建的卡（含同窗受阻的那张）；t_old_done 早于锚点，必须不在窗内
    assert [c["id"] for c in disp["cards"]] == [
        "t_child_a", "t_child_b", "t_child_c", "t_blocked"]
    # 如实的边界：库里确实没有父子链证据，所以归属只能是推断
    assert snap["link_evidence"] == {"task_links": 0,
                                     "created_with_creator_task_id": 0}


def test_stall_and_overrun_are_two_independent_gauges(tmp_path):
    snap = _snapshot(_make_board(tmp_path))
    by_id = {c["id"]: c for c in snap["running"]}

    healthy, stalled, overrun = by_id["t_child_a"], by_id["t_child_b"], by_id["t_child_c"]
    assert (healthy["stalled"], healthy["overrun"]) == (False, False)
    assert healthy["elapsed_seconds"] == 600
    assert healthy["heartbeat_age_seconds"] == 60
    # 心跳 20 分钟没来 ⇒ 停滞；预算还剩得多 ⇒ 不算超预算
    assert (stalled["stalled"], stalled["overrun"]) == (True, False)
    # 心跳新鲜但已跑超 300s 预算 ⇒ 只有超预算亮
    assert (overrun["stalled"], overrun["overrun"]) == (False, True)
    assert {c["id"] for c in snap["stalled"]} == {"t_child_b", "t_child_c"}


def test_blocked_reason_comes_from_events_not_only_status(tmp_path):
    snap = _snapshot(_make_board(tmp_path))
    blocked = snap["blocked"][0]
    assert blocked["block_kind"] == "needs_input"
    assert "串行放行闸门" in blocked["block_reason"]
    # 事件计数留给「为什么这张卡反复不动」的追问
    assert blocked["event_counts"] == {"blocked": 1}
    child = next(c for c in snap["running"] if c["id"] == "t_child_a")
    assert child["last_event"] == "heartbeat"
    assert child["event_counts"] == {"heartbeat": 1, "commented": 1, "spawned": 1}


def test_last_event_follows_timestamp_not_insert_order(tmp_path):
    """补记的旧事件（insert 在后、时间在前）不许被当成最新进度——盯梢最怕读反方向。"""
    home = _make_board(tmp_path)
    db = home / "kanban" / "boards" / "test-board" / "kanban.db"
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                 "VALUES ('t_child_a', 8, 'commented', '{\"len\": 1}', ?)", (NOW - 500,))
    conn.commit()
    conn.close()
    snap = _snapshot(home)
    child = next(c for c in snap["running"] if c["id"] == "t_child_a")
    assert child["last_event"] == "heartbeat"
    assert child["last_event_at"] == NOW - 60


def test_signature_does_not_drift_when_wall_clock_moves(tmp_path):
    """轮询本身不是进展：事件没动、也没跨过阈值 ⇒ 指纹必须不变（否则 --watch 刷屏）。"""
    home = _make_board(tmp_path)
    early = _snapshot(home, now=NOW)
    late = _snapshot(home, now=NOW + 120)
    assert early["running"][0]["elapsed_seconds"] + 120 == late["running"][0]["elapsed_seconds"]
    assert kb.signature([early]) == kb.signature([late])
    # 但跨过停滞阈值是指纹该抓的真变化——不播报就等于没监听
    assert kb.signature([_snapshot(home, now=NOW + 1200)]) != kb.signature([early])


def test_structured_link_wins_over_time_window(tmp_path):
    """有 creator_task_id 就必须按链接报，不许退回时间窗——链接是硬证据。"""
    home = _make_board(tmp_path)
    db = home / "kanban" / "boards" / "test-board" / "kanban.db"
    conn = sqlite3.connect(db)
    conn.executemany(
        "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
        "VALUES (?,?,?,?,?)",
        [("t_child_a", None, "created",
          json.dumps({"creator_task_id": "t_orch", "parents": []}), NOW - 700),
         ("t_child_c", None, "created",
          json.dumps({"creator_task_id": "t_orch", "parents": []}), NOW - 620)])
    conn.execute("INSERT INTO task_links (parent_id, child_id) VALUES ('t_orch', 't_child_b')")
    conn.commit()
    conn.close()

    snap = _snapshot(home)
    disp = next(d for d in snap["dispatches"] if d["orchestrator"]["id"] == "t_orch")
    assert disp["attribution"] == "creator_task_id"
    assert disp["window_from"] is None                  # 用链接时不交时间窗锚点
    assert [c["id"] for c in disp["cards"]] == ["t_child_a", "t_child_b", "t_child_c"]
    # t_blocked 没有时间戳链接 ⇒ 有链的分派里不该混进靠时间凑出来的卡
    assert "t_blocked" not in [c["id"] for c in disp["cards"]]
    assert snap["link_evidence"] == {"task_links": 1, "created_with_creator_task_id": 2}


def test_render_shows_elapsed_against_budget_not_elapsed_alone(tmp_path):
    """在跑卡要连预算一起报：只听「已跑 2013s」没法判断还剩多少，等 ⚠超预算 出现时
    卡片已经被 kill 了。没有预算的卡不许渲染出 `/None` 这种假分数。"""
    snap = _snapshot(_make_board(tmp_path))
    text = kb.render([snap])
    assert "run=600s/2700s" in text                      # t_child_a：已跑/预算
    assert "run=600s/300s" in text                       # t_child_c：已跑到预算的 2 倍
    no_budget = [c for d in snap["dispatches"] for c in d["cards"]]
    # 分派列表和「需人看」列表里是两份不同的卡字典，两边都得抹掉预算才测得准
    for pool in (no_budget, snap["running"], snap["stalled"]):
        for c in pool:
            c["max_runtime_seconds"] = None
    text = kb.render([snap])
    assert "run=600s" in text and "/None" not in text and "run=600s/" not in text


def test_render_and_signature_drive_the_watcher(tmp_path):
    snap = _snapshot(_make_board(tmp_path))
    text = kb.render([snap])
    assert "统筹卡 t_orch" in text and "attribution" not in text  # 文本态不撒机器字段名
    assert "⚠ 需人看：2 张停滞/超预算" in text
    assert "串行放行闸门" in text

    assert kb.signature([snap]) == kb.signature([snap])           # 进度没动 ⇒ 指纹不变
    moved = _snapshot(_make_board(tmp_path / "b2"))
    for c in moved["running"]:
        if c["id"] == "t_child_a":
            c["heartbeat_at"] += 1                                # 心跳真落了一次
    assert kb.signature([snap]) != kb.signature([moved])          # 真进展 ⇒ 指纹变


def test_watch_emits_once_per_change(tmp_path, monkeypatch):
    """监听的去重口径：进度没动的轮次不许反复播报，动了的必须播报。"""
    home = _make_board(tmp_path)
    seq = [_snapshot(home), _snapshot(home), _snapshot(home)]
    seq[2]["running"][0]["heartbeat_at"] = NOW - 1
    feed = iter(seq)
    monkeypatch.setattr(kb, "snapshot_all", lambda **kw: [next(feed)])
    slept: list[int] = []
    monkeypatch.setattr(kb.time, "sleep", lambda n: slept.append(n))

    calls: list[str] = []
    kb.watch(3, calls.append, should_stop=lambda: len(slept) >= 3)
    assert len(calls) == 2
    assert slept == [3, 3, 3]


def test_blocked_card_outside_dispatch_window_is_still_listed(tmp_path):
    """「谁在等放行」不能只报时间窗内的——窗外受阻卡才是闸门压着的主体。"""
    home = _make_board(tmp_path)
    db = home / "kanban" / "boards" / "test-board" / "kanban.db"
    conn = sqlite3.connect(db)
    conn.execute(
        f"INSERT INTO tasks ({_TASK_COLS}) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("t_pre_block", "FC-16：远端 CI（窗外）", "body", "engineer", "blocked", 0,
         "openclaw", NOW - 5000, None, None, "dir", "/tmp", "needs_input",
         1200, None, None, 0, None))
    conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
                 "VALUES ('t_pre_block', NULL, 'blocked', ?, ?)",
                 (json.dumps({"reason": "串行放行闸门：每收口一张再放行一张"}), NOW - 4900))
    conn.commit()
    conn.close()

    text = kb.render([_snapshot(home)])
    assert "受阻待放行：1 张" in text
    assert text.count("t_pre_block") == 1
    # 窗内已播报的卡不重复刷第二遍
    assert text.count("t_blocked") == 1


def test_api_kanban_endpoint_serves_the_same_snapshot(tmp_path, monkeypatch):
    """Web 看板的 /api/kanban 与 CLI 必须同源同口径，否则「UI 说在跑而 CLI 说停滞」。"""
    import http.client
    import threading
    from http.server import ThreadingHTTPServer

    from hermes_board.server import make_handler
    from hermes_board.store import connect, init_db

    home = _make_board(tmp_path / "hermes")
    monkeypatch.setenv("HERMES_HOME", str(home))
    hub_db = tmp_path / "hub.db"
    conn = connect(hub_db)
    init_db(conn)
    conn.close()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub_db))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        host, port = httpd.server_address
        client = http.client.HTTPConnection(host, port, timeout=5)
        client.request("GET", "/api/kanban?board=test-board")
        resp = client.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        client.close()
    finally:
        httpd.shutdown()

    assert resp.status == 200
    assert body[0]["slug"] == "test-board"
    assert body[0]["dispatches"][0]["orchestrator"]["id"] == "t_orch"
    assert body[0]["link_evidence"]["task_links"] == 0


def test_missing_home_is_honest_and_creates_nothing(tmp_path):
    empty = tmp_path / "nope"
    assert kb.discover_boards(empty) == []
    assert kb.snapshot_all(home=empty) == []
    assert not empty.exists()                      # 观察层不许顺手建目录
    board = {"slug": "gone", "name": "gone", "workdir": "", "db": str(tmp_path / "x.db")}
    assert kb.board_snapshot(board, now=NOW)["error"] == "missing_db"


def test_reads_never_write_the_board_db(tmp_path):
    home = _make_board(tmp_path)
    db = home / "kanban" / "boards" / "test-board" / "kanban.db"
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    kb.snapshot_all(home=home, now=NOW)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    stray = sorted(p.name for p in db.parent.iterdir() if p.name != "kanban.db"
                   and p.name != "board.json")
    assert stray == []                             # 不落 -wal / -shm / 空库


def test_cli_kanban_reads_env_home_and_needs_no_hub_db(tmp_path, monkeypatch, capsys):
    home = _make_board(tmp_path / "hermes")
    hub_db = tmp_path / "state" / "board.db"
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr("hermes_board.cli.DEFAULT_DB", str(hub_db))
    now = int(time.time())

    # 真库形状：卡的 created_at 用 epoch，观察层按同一口径出数
    db = home / "kanban" / "boards" / "test-board" / "kanban.db"
    conn = sqlite3.connect(db)
    conn.execute("UPDATE tasks SET created_at=?, started_at=?, last_heartbeat_at=? "
                 "WHERE id IN ('t_orch','t_child_a','t_child_b','t_child_c','t_blocked')",
                 (now - 100, now - 50, now - 10))
    conn.commit()
    conn.close()

    assert cli.main(["kanban", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["slug"] == "test-board"
    assert payload[0]["dispatches"][0]["orchestrator"]["status"] == "running"

    assert cli.main(["kanban", "--board", "no-such-board"]) == 0
    assert capsys.readouterr().out.strip() == "KANBAN_NO_BOARDS: 没有可读的看板库（HERMES_HOME 指对了吗）"
    assert not hub_db.exists()                     # kanban 子命令不得建中枢库


def test_archived_is_not_the_same_as_finished(tmp_path):
    """状态是声明、最后一次 run 是事实：archived 配上 timed_out/crashed 就是没跑成。

    2026-11-06 实测 inspect-robot-ws 板 15 张闭环卡里 5 张是这个形状（含三张统筹卡），
    只看 tasks.status 会把失败数进产出里，所以这一层必须单独成列、单独播报。
    """
    home = _make_board(tmp_path)
    db = home / "kanban" / "boards" / "test-board" / "kanban.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, "
                 "status TEXT, outcome TEXT, started_at INTEGER, ended_at INTEGER, "
                 "max_runtime_seconds INTEGER, summary TEXT, error TEXT)")
    conn.execute(
        f"INSERT INTO tasks ({_TASK_COLS}) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("t_arch_dead", "P0-2 只读诊断（跑挂了归档）", "body", "architect", "archived", 0,
         "openclaw", NOW - 4000, NOW - 3900, NOW - 3000, "dir", "/tmp", None,
         1200, None, 11, 2, None))
    conn.executemany(
        "INSERT INTO task_runs (id, task_id, status, outcome, started_at, ended_at, "
        "max_runtime_seconds, summary, error) VALUES (?,?,?,?,?,?,?,?,?)",
        [
            # 收口卡：真跑完
            (3, "t_old_done", "done", "completed", NOW - 4900, NOW - 3000, 5400, "已合入", None),
            # 归档卡：最后一次 run 超时 ⇒ 归档≠完成
            (11, "t_arch_dead", "timed_out", "timed_out", NOW - 3900, NOW - 3000, 1200,
             None, "超预算被 kill"),
        ])
    conn.commit()
    conn.close()

    snap = _snapshot(home)
    by = {c["id"]: c for c in snap["terminal_recent"]}
    assert by["t_old_done"]["closed_unfinished"] is False
    assert by["t_old_done"]["last_run_outcome"] == "completed"
    assert by["t_arch_dead"]["closed_unfinished"] is True
    assert by["t_arch_dead"]["last_run_outcome"] == "timed_out"
    assert [c["id"] for c in snap["closed_unfinished"]] == ["t_arch_dead"]

    text = kb.render([snap])
    assert "闭环但未跑成：1 张" in text
    assert "⚠未跑成（最后一次 run=timed_out）" in text
