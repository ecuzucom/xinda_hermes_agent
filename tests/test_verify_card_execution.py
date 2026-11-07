"""任务卡执行效果验证器（scripts/verify_card_execution.py）的信息架构契约。

钉住四件事：
1. **状态是声明、运行结果是事实**：done 卡若最后一次 run 的 outcome 不是
   completed，判 `done_outcome_mismatch`；archived 卡若最后一次 run 以
   timed_out/crashed/reclaimed 收场，判 `archived_unfinished`——归档不等于完成
   （2026-11-06 实测 inspect-robot-ws 板 15 张闭环卡里 5 张正是这一类）。
2. **交付证据要落地**：run completed 但 result 与 run.summary 都空 ⇒ 只是声称，
   判 `done_without_deliverable`。
3. **两张时钟不在这里重算**：运行中卡的 stalled/overrun/unmeasured 一律取自
   hermes_board.kanban 快照（FC-36 口径唯一），验证器不许自己算 attempt。
4. **只读 + 不外带正文**：默认 `--json` 不含 result/summary 正文；跑完不许在板
   目录留 -wal/-shm 或任何新文件。

跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_verify_card_execution.py -q
"""
from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import verify_card_execution as vce  # noqa: E402

_TASK_COLS = ("id, title, assignee, status, created_at, started_at, completed_at, "
              "result, max_runtime_seconds, last_heartbeat_at, current_run_id, "
              "consecutive_failures, last_failure_error, completion_contract, "
              "block_kind")


def _board(root: Path) -> Path:
    """建一张按真实列名的假板；时间全部相对当下，因为快照用运行时 clock。"""
    now = int(time.time())
    board_dir = root / "kanban" / "boards" / "verify-test"
    board_dir.mkdir(parents=True, exist_ok=True)
    (board_dir / "board.json").write_text(
        json.dumps({"slug": "verify-test", "name": "验证板"}), encoding="utf-8")
    db = board_dir / "kanban.db"
    conn = sqlite3.connect(db)
    conn.execute(f"CREATE TABLE tasks ({_TASK_COLS})")
    conn.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT)")
    conn.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, "
                 "run_id INTEGER, kind TEXT, payload TEXT, created_at INTEGER)")
    conn.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, "
                 "status TEXT, outcome TEXT, started_at INTEGER, ended_at INTEGER, "
                 "max_runtime_seconds INTEGER, last_heartbeat_at INTEGER, "
                 "summary TEXT, error TEXT, metadata TEXT)")
    conn.execute("CREATE TABLE task_attachments (id INTEGER PRIMARY KEY, task_id TEXT,"
                 " filename TEXT, created_at INTEGER)")

    def task(tid, title, status, result=None, run_id=None, budget=3600,
             beat=None, started=None, completed=None, assignee="engineer",
             fails=0, last_err=None, block_kind=None):
        return (tid, title, assignee, status, now - 3000, started, completed,
                result, budget, beat, run_id, fails, last_err, "local-only", block_kind)

    conn.executemany(
        f"INSERT INTO tasks ({_TASK_COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            task("t_ok", "已完成且有交付", "done", result="已落地并通过测试",
                 run_id=1, started=now - 2900, completed=now - 100, beat=now - 200),
            task("t_empty", "声称完成无正文", "done", run_id=2,
                 started=now - 2900, completed=now - 100, beat=now - 200),
            # 卡说 done，最后一次 run 却是 timed_out ⇒ 声明与事实漂移
            task("t_drift", "done 但 run 超时", "done", result="看起来完成了",
                 run_id=3, started=now - 2900, completed=now - 100,
                 beat=now - 200, fails=2, last_err="timed out"),
            # 归档 ≠ 完成
            task("t_arch", "跑挂了就归档", "archived", run_id=4,
                 started=now - 2900, completed=now - 100, beat=now - 200, fails=3,
                 last_err="crashed"),
            # 归档卡的 run 以一个**两档枚举都不认识**的 outcome 收场（上游新增字面值）
            task("t_arch_odd", "归档但 outcome 陌生", "archived", run_id=8,
                 started=now - 2900, completed=now - 100, beat=now - 200, fails=1),
            task("t_run_ok", "健康在跑", "running", run_id=5,
                 started=now - 800, beat=now - 30),
            # 本次尝试已跑超自己的预算
            task("t_over", "超预算", "running", run_id=6, budget=300,
                 started=now - 800, beat=now - 30, assignee="architect"),
            # 心跳停了 20 分钟
            task("t_stall", "心跳停滞", "running", run_id=7, budget=5400,
                 started=now - 800, beat=now - 1200),
            task("t_blocked", "受阻有原因", "blocked", budget=None,
                 fails=1, last_err="需要人工批准", block_kind="needs_human"),
            task("t_todo", "还没开始", "todo", budget=None),
        ])

    conn.executemany(
        "INSERT INTO task_runs (id, task_id, status, outcome, started_at, ended_at, "
        "max_runtime_seconds, last_heartbeat_at, summary, error) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (1, "t_ok", "done", "completed", now - 2900, now - 100, 3600, now - 200, "完成", None),
            (2, "t_empty", "done", "completed", now - 2900, now - 100, 3600, now - 200, None, None),
            (3, "t_drift", "timed_out", "timed_out", now - 2900, now - 100, 3600, now - 200, None, "超时"),
            (4, "t_arch", "crashed", "crashed", now - 2900, now - 100, 3600, now - 200, None, "崩了"),
            (5, "t_run_ok", "running", None, now - 800, None, 3600, now - 30, None, None),
            (6, "t_over", "running", None, now - 800, None, 300, now - 30, None, None),
            (7, "t_stall", "running", None, now - 800, None, 5400, now - 1200, None, None),
            (8, "t_arch_odd", "done", "quantum_fizzled", now - 2900, now - 100,
             3600, now - 200, None, None),
        ])
    conn.executemany(
        "INSERT INTO task_events (id, task_id, kind, payload, created_at) VALUES (?,?,?,?,?)",
        [
            (1, "t_ok", "completed", None, now - 100),
            (2, "t_drift", "timed_out", json.dumps({"reason": "超预算"}), now - 100),
            (3, "t_arch", "crashed", json.dumps({"reason": "worker 退出"}), now - 100),
            (4, "t_blocked", "blocked", json.dumps({"reason": "需要人工批准"}), now - 500),
            (5, "t_run_ok", "heartbeat", None, now - 30),
        ])
    conn.commit()
    conn.close()
    return db


def _results(root: Path) -> dict[str, dict]:
    _board(root)
    boards = vce.kanban.discover_boards(root)
    assert [b["slug"] for b in boards] == ["verify-test"]
    return {r["id"]: r for r in vce.verify_board(boards[0])}


def _stdout_json(root: Path, extra: list[str] = ()) -> list[dict]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = vce.main(["--home", str(root), "--json", *extra])
    assert rc == 1, "存在漂移卡时退出码必须非零，不能报成「效果已验证」"
    return json.loads(buf.getvalue())


def test_status_is_a_claim_run_is_a_fact(tmp_path):
    got = _results(tmp_path)
    assert got["t_ok"]["verdict"] == "done_verified"
    assert got["t_drift"]["verdict"] == "done_outcome_mismatch"
    assert got["t_arch"]["verdict"] == "archived_unfinished"
    # 事件链要能自证：归档那张最后一个非心跳事件是 crashed
    assert got["t_arch"]["last_event"] == "crashed"


def test_success_verdict_follows_the_single_source(tmp_path, monkeypatch):
    """「跑完」的取值只有 kanban.RUN_SUCCESS 一处真源（FR-V2，adr/0005 同一纪律）。

    判据必须在**运行时**取自 kanban：这里把它的字面值换成哨兵，验证器的运行层
    判定就得跟着翻。谁在本地抄一份 `("completed",)`，这条用例立刻红——抄来的
    那份一旦和上游漂移，效果统计会一半说跑完、一半说没跑成。
    """
    db = _board(tmp_path)
    board = vce.kanban.discover_boards(tmp_path)[0]

    def verdicts():
        return {r["id"]: r["verdict"] for r in vce.verify_board(board)}

    monkeypatch.setattr(vce.kanban, "RUN_SUCCESS", "shipped")
    # 哨兵之下，outcome=completed 的 done 卡不再是「跑完」
    assert verdicts()["t_ok"] == "done_outcome_mismatch"
    # 反向也要成立：改判据后 outcome=shipped 才算跑完（不是「一律判红」）
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE task_runs SET outcome='shipped' WHERE task_id='t_drift'")
    assert verdicts()["t_drift"] == "done_verified"


def test_unknown_outcome_literal_is_named_not_absorbed(tmp_path):
    """两档枚举都不认识的 outcome 字面值要说「陌生」，不许谎报成「从未有 run」。

    上游 hermes 给 task_runs.outcome 新增一档（或本仓 RUN_FAILED 抄漏）时，这张卡
    仍然是**没跑成**，必须留在退出码 1 的集合里；但它同时是一条补枚举的信号，
    被并入 archived_no_run 就等于把新字面值悄悄吃掉（FC-52「认得 foreign 形状」同族）。
    """
    got = _results(tmp_path)
    row = got["t_arch_odd"]
    assert row["verdict"] == "archived_unknown_outcome"
    assert "quantum_fizzled" in row["reason"]
    assert "从未有 run" not in row["reason"]
    assert row["verdict"] in vce.BAD, "陌生 outcome 仍属未跑成，不许被算成产出"


def test_completed_run_without_deliverable_is_only_a_claim(tmp_path):
    got = _results(tmp_path)
    assert got["t_empty"]["verdict"] == "done_without_deliverable"
    assert (got["t_empty"]["result_chars"], got["t_empty"]["summary_chars"]) == (0, 0)


def test_running_cards_reuse_the_kanban_clock_flags(tmp_path):
    got = _results(tmp_path)
    assert got["t_run_ok"]["verdict"] == "running_healthy"
    assert got["t_over"]["verdict"] == "running_overrun"
    assert got["t_stall"]["verdict"] == "running_stalled"
    # attempt 时钟取自快照（运行时 clock），验证器不自己造第二套
    assert 795 <= got["t_over"]["attempt_elapsed_seconds"] <= 805
    assert got["t_over"]["budget_seconds"] == 300


def test_blocked_and_queued_buckets(tmp_path):
    got = _results(tmp_path)
    assert got["t_blocked"]["verdict"] == "blocked_with_reason"
    assert got["t_todo"]["verdict"] == "not_started"


def test_json_output_keeps_worker_text_out_by_default(tmp_path):
    _board(tmp_path)
    rows = _stdout_json(tmp_path)
    assert all("_result_text" not in r and "_summary_text" not in r for r in rows)
    # 长度可以外带，正文不行：默认汇里没有任何结论原文
    assert any(r["result_chars"] for r in rows)


def test_text_flag_truncates_to_requested_width(tmp_path):
    _board(tmp_path)
    rows = _stdout_json(tmp_path, ["--text", "5"])
    ok = next(r for r in rows if r["id"] == "t_ok")
    assert len(ok["_result_text"]) <= 5


def test_read_only_leaves_no_sidecar_files(tmp_path):
    _results(tmp_path)
    db = tmp_path / "kanban" / "boards" / "verify-test" / "kanban.db"
    strays = sorted(p.name for p in db.parent.iterdir()
                    if p.name not in ("kanban.db", "board.json"))
    assert strays == []
