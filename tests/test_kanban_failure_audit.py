"""kanban 运行时词表 → 归因层的对账判据（2026-11-06 失败率分析的落地）。

背景读数：四块看板 task_runs 的状态词表是 crashed/timed_out/done/completed/blocked/
reclaimed/running，与 errors.TERMINAL_STATUSES 的六态**不相交**，于是看板侧的
失败率/KPI 恒为 0/0——在看不见的数据上做优化判断。本文件钉三件事：
① 词表必须全覆盖，出现没登记过的状态要**报出来**而不是静默丢出分母；
② 桶计数与失败率必须能从一张夹具板精确复算；
③ 取数只读，不许在看板上留下 -wal / -shm（FC-35 的既有口径）。
"""
import hashlib
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from hermes_board import errors as E  # noqa: E402
from scripts import kanban_failure_audit as KFA  # noqa: E402

# 2026-11-06 从四块现网板复算到的实际取值集合（hermes-agent 板当日为空板）
OBSERVED_RUN_STATUSES = {"completed", "crashed", "done", "blocked", "timed_out",
                         "reclaimed", "running"}
OBSERVED_TASK_STATUSES = {"done", "blocked", "archived", "todo", "running", "ready"}

CANON_BUCKETS = set(E.TASK_STATUSES) | {"success_bucket", "blocked", "archived",
                                         E.STATUS_LABEL["unknown"]}


def _canonical(status, table):
    return (KFA.canon_run_status(status) if table == "task_runs"
            else KFA.canon_task_status(status))


def test_run_and_task_vocab_is_total_over_production_values():
    """现网出现过的每个状态都必须落进一个具名桶——不许有第三种「不算成功也不算失败」。"""
    for s in OBSERVED_RUN_STATUSES:
        assert _canonical(s, "task_runs") not in ("", None), f"run 状态 {s} 无桶"
    for s in OBSERVED_TASK_STATUSES:
        assert _canonical(s, "tasks") not in ("", None), f"task 状态 {s} 无桶"


def test_unmapped_status_is_reported_not_dropped():
    """牙齿用例：运行时新增一个没登记的状态时，判据必须把它列进 unmapped，
    而不是让它悄悄消失在分母里（那会让失败率虚高或虚低，且无从归因）。"""
    assert _canonical("quantum_killed", "task_runs") == KFA.UNMAPPED
    assert _canonical("recycled", "tasks") == KFA.UNMAPPED


def test_bucket_semantics_do_not_move_the_denominator():
    """FC-31 裁定 B 的口径：尺子不动。timeout/interrupted 仍计入失败分母，
    running 与 blocked 是活跃/等待态、不进分母。"""
    assert KFA.is_terminal_bucket(_canonical("timed_out", "task_runs")) is True
    assert KFA.is_terminal_bucket(_canonical("crashed", "task_runs")) is True
    assert KFA.is_terminal_bucket(_canonical("reclaimed", "task_runs")) is True
    assert KFA.is_terminal_bucket(_canonical("running", "task_runs")) is False
    assert KFA.is_terminal_bucket(_canonical("blocked", "task_runs")) is False
    assert KFA.is_terminal_bucket(_canonical("done", "task_runs")) is True


def _make_board(path):
    c = sqlite3.connect(str(path))
    c.execute("create table tasks (id text primary key, status text, block_kind text,"
              " max_runtime_seconds int)")
    c.execute("create table task_runs (id text primary key, task_id text, status text,"
              " error text, started_at int, ended_at int, max_runtime_seconds int,"
              " last_heartbeat_at int)")
    # 3 成功 / 2 超时（其中 1 条 attempt 墙钟其实没到预算）/ 1 崩溃 / 1 阻塞无原因 / 1 在飞
    rows = [
        ("t1", [("done", 100, 200, 3600), ("done", 10, 40, 3600), ("completed", 5, 55, 3600)]),
        ("t2", [("timed_out", 0, 3600, 3600)]),
        ("t3", [("timed_out", 1000, 1400, 3600)]),
        ("t4", [("crashed", 100, 120, 3600)]),
        ("t5", [("reclaimed", 100, 130, 3600)]),
    ]
    for tid, runs in rows:
        c.execute("insert into tasks values (?,?,?,?)",
                  (tid, "done" if tid.startswith(("t1",)) else "blocked" if tid == "t6" else "running",
                   None, 3600))
        for i, (st, s, e_, budget) in enumerate(runs, 1):
            c.execute("insert into task_runs values (?,?,?,?,?,?,?,?)",
                      (f"{tid}-r{i}", tid, st, None, s, e_, budget, e_))
    c.execute("insert into tasks values (?,?,?,?)", ("t6", "blocked", None, 3600))
    c.execute("insert into task_runs values (?,?,?,?,?,?,?,?)",
              ("t6-r1", "t6", "blocked", None, 5, None, 3600, 5))
    c.execute("insert into tasks values (?,?,?,?)", ("t7", "running", None, 3600))
    c.execute("insert into task_runs values (?,?,?,?,?,?,?,?)",
              ("t7-r1", "t7", "running", None, 900, None, 3600, 950))
    c.commit()
    c.close()


def test_board_audit_counts_buckets_and_keeps_non_terminal_out(tmp_path):
    db = tmp_path / "kanban.db"
    _make_board(db)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    rep = KFA.audit_board(str(db))

    assert rep["buckets"]["success"] == 3
    assert rep["buckets"]["timeout"] == 2
    assert rep["buckets"]["failed"] == 1
    assert rep["buckets"]["interrupted"] == 1
    assert rep["terminal_runs"] == 7                      # running/blocked 不进分母
    assert rep["failed_runs"] == 4                        # timeout×2 + failed×1 + interrupted×1
    assert rep["unmapped"] == []
    # 误熔断候选：attempt 墙钟没到预算却被记成 timed_out
    assert rep["overrun_suspects"] == [{"task_id": "t3", "attempt_elapsed_seconds": 400,
                                       "max_runtime_seconds": 3600}]
    # blocked 无原因面（xinda 15/15、yiye 3/3 的形态在这里必须可见）
    assert rep["blocked_without_kind"] == ["t6"]

    assert hashlib.sha256(db.read_bytes()).hexdigest() == before, "取数改写了看板"
    for suffix in ("-wal", "-shm"):
        assert not os.path.exists(str(db) + suffix), f"只读口用错了，留下 {suffix}"


def test_audit_boards_end_to_end_reports_failure_rate(tmp_path):
    home = tmp_path / "boards"
    for slug in ("alpha-ws", "beta-ws"):
        (home / slug).mkdir(parents=True)
        _make_board(home / slug / "kanban.db")
    out = KFA.audit_boards(str(home))
    assert set(out["boards"]) == {"alpha-ws", "beta-ws"}
    assert out["totals"]["terminal_runs"] == 14
    assert out["totals"]["failed_runs"] == 8
    assert abs(out["totals"]["failure_rate"] - 8 / 14) < 1e-9


def _make_lever_board(path):
    """一张专供「降失败率判据」的夹具板：截断/卡死/无预算/同参重派各占一条。"""
    c = sqlite3.connect(str(path))
    c.execute("create table tasks (id text primary key, status text, block_kind text,"
              " max_runtime_seconds int)")
    c.execute("create table task_runs (id text primary key, task_id text, status text,"
              " error text, started_at int, ended_at int, max_runtime_seconds int,"
              " last_heartbeat_at int)")
    runs = [
        # 同参重派两次，都被杀且心跳都是新鲜的 ⇒ 截断，不是卡死
        ("t11-r1", "t11", "timed_out", 0, 1800, 1800, 1770),
        ("t11-r2", "t11", "timed_out", 2000, 3816, 1800, 3790),
        # 崩溃但心跳早就停了 ⇒ 这一类才需要看门狗
        ("t12-r1", "t12", "crashed", 0, 300, None, 10),
        ("t13-r1", "t13", "done", 0, 200, 1800, 190),
    ]
    for row in runs:
        c.execute("insert into task_runs values (?,?,?,?,?,?,?,?)",
                  (row[0], row[1], row[2], None, row[3], row[4], row[5], row[6]))
    for tid, st in (("t11", "running"), ("t12", "running"), ("t13", "done")):
        c.execute("insert into tasks values (?,?,?,?)", (tid, st, None, None))
    c.commit()
    c.close()


def test_failure_rate_levers_are_measurable(tmp_path):
    db = tmp_path / "kanban.db"
    _make_lever_board(db)
    rep = KFA.audit_board(str(db))

    assert rep["terminal_runs"] == 4 and rep["failed_runs"] == 3
    # ① 无预算的终态：谈不上「超时」，也不许悄悄算进任何预算判据
    assert rep["no_budget_runs"] == 1
    # ② 被杀时的状态由心跳分开：3 条有证据，其中 2 条仍在干活
    assert rep["killed_with_heartbeat"] == 3
    assert rep["productive_at_kill"] == 2
    # ③ 同参重派必须点名（重派不改参数＝再烧一遍预算）
    assert rep["retry_without_change"] == [{"task_id": "t11", "attempts": 2,
                                            "max_runtime_seconds": 1800}]
    # ④ 成功/失败墙钟分开看，卡粒度才可读
    assert rep["elapsed_p50_by_bucket"]["success"] == 200
    assert rep["attempt_seconds_by_bucket"] == {"failed": 300, "success": 200,
                                               "timeout": 3616}
    assert rep["heartbeat_gap_max_seconds"] == 290   # 那条心跳早停的崩溃不被算成「在干活」
    assert rep["overrun_suspects"] == []      # 两条 timeout 都没「墙钟 < 预算」


def test_p50_helper_is_defined_on_small_samples():
    assert KFA._p50([]) is None
    assert KFA._p50([7]) == 7
    assert KFA._p50([1, 2, 3]) == 2


def test_lever_totals_roll_up_with_a_ratio(tmp_path):
    home = tmp_path / "boards" / "lever-ws"
    home.mkdir(parents=True)
    _make_lever_board(home / "kanban.db")
    out = KFA.audit_boards(str(tmp_path / "boards"))
    tot = out["totals"]
    assert tot["no_budget_runs"] == 1 and tot["retry_without_change"] == 1
    assert tot["productive_at_kill"] == 2 and tot["killed_with_heartbeat"] == 3
    assert abs(tot["productive_at_kill_share"] - 2 / 3) < 1e-9
    # 失败工时只累计终态 attempt（等回执的 blocked 不算在烧算力）
    assert tot["failed_seconds"] == 3916 and tot["success_seconds"] == 200


def test_cli_prints_verdict_line(tmp_path, capsys):
    home = tmp_path / "boards"
    (home / "alpha-ws").mkdir(parents=True)
    _make_board(home / "alpha-ws" / "kanban.db")
    assert KFA.main(["--boards-home", str(home)]) == 0
    printed = capsys.readouterr().out
    assert "KANBAN_FAILURE_AUDIT" in printed
    assert "unmapped=0" in printed
