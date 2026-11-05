"""失败趋势导出 CSV（增强迭代）：把趋势数据变成可导入表格/BI 的宽表。

钉住两件事：
1. `report.trend_csv` 是纯函数：每天一行，列为 `date,tasks,ok,fail,<error_type>...`，
   error_type 列稳定排序、当天无该类失败补 0；空数据只出表头不崩——下游 csv.DictReader
   对「列数不齐」很脆，宽表必须每行列数一致。
2. CLI `hermes_board export --table trend --days N [--cli ...]` 落这份 CSV 到 stdout，
   且与 failure_trend 同一套 filters 口径（导出数字要和看板对得上）。

全程只读、纯标准库。跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_trend_csv.py -q
"""
from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hermes_board import cli
from hermes_board.kpi import failure_trend
from hermes_board.report import trend_csv
from hermes_board.store import connect, init_db, upsert_task

D1 = "2026-11-01T10:00:00Z"
D2 = "2026-11-02T10:00:00Z"


def _seed(conn):
    for tid, cll, status, etype, ts in [
        ("a1", "qoder-cn", "success", "", D1),
        ("a2", "qoder-cn", "failed", "service_timeout", D1),
        ("b1", "qoder-cn", "denied", "permission_denied", D2),
        ("b2", "qoder-cn", "failed", "tool_error", D2),
        ("z9", "oagent", "failed", "tool_error", D2),
    ]:
        upsert_task(conn, {"task_id": tid, "cli": cll, "status": status,
                           "error_type": etype, "started_at": ts})
    conn.commit()


def _db(tmp_path):
    conn = connect(tmp_path / "board.db")
    init_db(conn)
    _seed(conn)
    return conn


def test_trend_csv_is_a_stable_wide_table(tmp_path):
    conn = _db(tmp_path)
    rows = list(csv.DictReader(io.StringIO(trend_csv(failure_trend(conn, days=3650)))))
    conn.close()
    assert rows[0]["date"] == "2026-11-01" and rows[0]["tasks"] == "2"
    assert rows[0]["service_timeout"] == "1"
    # 每行列数必须一致（宽表对 DictReader 友好）
    assert all(len(r) == len(rows[0]) for r in rows)
    # 当天没有该类失败补 0，而不是留空
    assert rows[0]["tool_error"] == "0"


def test_trend_csv_empty_is_header_only():
    out = trend_csv({"series": [], "days": [], "by_error_type": {}})
    header = list(csv.reader(io.StringIO(out)))[0]
    assert header[:4] == ["date", "tasks", "ok", "fail"]
    assert list(csv.DictReader(io.StringIO(out))) == []


def test_cli_export_trend_honours_filter(tmp_path, capsys):
    db = tmp_path / "board.db"
    conn = connect(db)
    init_db(conn)
    _seed(conn)
    conn.close()
    rc = cli.main(["--db", str(db), "export", "--table", "trend",
                   "--days", "3650", "--cli", "qoder-cn"])
    out = capsys.readouterr().out
    assert rc == 0
    rows = list(csv.DictReader(io.StringIO(out)))
    # 过滤掉 oagent 的 z9：2026-11-02 只剩 permission_denied + tool_error 两失败
    assert sum(int(r["fail"]) for r in rows) == 3
    assert "date,tasks,ok,fail" in out
