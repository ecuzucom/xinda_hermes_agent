"""失败趋势可视化（增强迭代）：把「哪天、哪类失败在抬头」一眼看出来。

钉住三件事：
1. `kpi.failure_trend` 按天给出 tasks/ok/fail，并按 error_type × 天拆分失败计数，
   与 KPI/报告同一套 filters 口径（观察层唯一真源，杜绝「趋势与总览数字对不上」）；
2. `report.render_trend_chart` 是纯函数：失败量大的天柱子更长，输出含 error_type 图例；
   空输入不得抛异常，返回占位串——报告里没数据是常态，可视化不能因此崩；
3. 报告 markdown 内嵌失败趋势图；CLI `hermes_board trend` 把图打到终端。

全程只读、纯标准库。跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_failure_trend.py -q
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import cli
from hermes_board.kpi import failure_trend
from hermes_board.report import build_summary, render_trend_chart, to_markdown
from hermes_board.store import connect, init_db, upsert_task

# 两天窗口，均落在真实 now 之前（days=3650 兜住，不随系统时钟漂移）
D1 = "2026-11-01T10:00:00Z"
D2 = "2026-11-02T10:00:00Z"


def _db(tmp_path):
    conn = connect(tmp_path / "board.db")
    init_db(conn)
    return conn


def _seed(conn):
    """两天共 6 个任务：D1 失败集中在 service_timeout，D2 失败分散在 permission_denied/tool_error。"""
    seed = [
        ("a1", "qoder-cn", "success", "", D1),
        ("a2", "qoder-cn", "failed", "service_timeout", D1),
        ("a3", "qoder-cn", "timeout", "service_timeout", D1),
        ("b1", "qoder-cn", "success", "", D2),
        ("b2", "qoder-cn", "denied", "permission_denied", D2),
        ("b3", "oagent", "failed", "tool_error", D2),
    ]
    for tid, cll, status, etype, ts in seed:
        upsert_task(conn, {"task_id": tid, "cli": cll, "status": status,
                           "error_type": etype, "started_at": ts})
    conn.commit()


# ── failure_trend：数据底座 ──────────────────────────────────────────


def test_failure_trend_per_day_counts(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    trend = failure_trend(conn, days=3650)
    series = {r["d"]: r for r in trend["series"]}
    assert trend["days"] == sorted(trend["days"])          # 按天升序
    assert series["2026-11-01"]["tasks"] == 3 and series["2026-11-01"]["fail"] == 2
    assert series["2026-11-02"]["tasks"] == 3 and series["2026-11-02"]["fail"] == 2
    conn.close()


def test_failure_trend_breaks_down_by_error_type(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    trend = failure_trend(conn, days=3650)
    by_et = trend["by_error_type"]
    assert by_et["service_timeout"]["2026-11-01"] == 2
    assert by_et["permission_denied"]["2026-11-02"] == 1
    assert by_et["tool_error"]["2026-11-02"] == 1
    # 某类失败在没发生的那天补 0，好让图例对齐每列
    assert by_et["service_timeout"].get("2026-11-02", 0) == 0
    conn.close()


def test_failure_trend_honours_filters(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    trend = failure_trend(conn, days=3650, filters={"cli": "qoder-cn"})
    assert sum(r["tasks"] for r in trend["series"]) == 5   # 排除 oagent 的 b3
    assert "tool_error" not in trend["by_error_type"]
    conn.close()


# ── render_trend_chart：纯函数可视化 ────────────────────────────────


def test_render_chart_scales_bars_by_failure(tmp_path):
    conn = _db(tmp_path)
    # D1 三个失败、D2 一个失败：D1 的柱子必须严格更长
    for tid, ts in [("x1", D1), ("x2", D1), ("x3", D1), ("y1", D2)]:
        upsert_task(conn, {"task_id": tid, "cli": "qoder-cn", "status": "failed",
                           "error_type": "tool_error", "started_at": ts})
    conn.commit()
    chart = render_trend_chart(failure_trend(conn, days=3650))
    conn.close()
    line_d1 = next(ln for ln in chart.splitlines() if "2026-11-01" in ln)
    line_d2 = next(ln for ln in chart.splitlines() if "2026-11-02" in ln)
    assert line_d1.count("█") > line_d2.count("█") > 0
    assert "tool_error" in chart          # error_type 图例在正文里


def test_render_chart_empty_is_graceful():
    # 没任务时不能抛异常，也不能画出一个误导性的空表头
    out = render_trend_chart({"series": [], "days": [], "by_error_type": {}})
    assert isinstance(out, str) and out.strip()
    assert "█" not in out


# ── 接线：报告内嵌 + CLI 终端出口 ────────────────────────────────────


def test_markdown_report_embeds_trend_chart(tmp_path):
    conn = _db(tmp_path)
    _seed(conn)
    md = to_markdown(build_summary(conn, {"cli": "qoder-cn"}))
    conn.close()
    assert "失败趋势" in md
    assert "█" in md
    assert "service_timeout" in md


def test_cli_trend_prints_chart(tmp_path, capsys):
    db = tmp_path / "board.db"
    conn = connect(db)
    init_db(conn)
    _seed(conn)
    conn.close()
    rc = cli.main(["--db", str(db), "trend", "--days", "3650"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "失败趋势" in out and "█" in out
