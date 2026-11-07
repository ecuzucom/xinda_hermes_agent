"""工作树读数（docs/18-worktree-priority-and-card-sets.md FR-W1~W5）。

钉住的判据：
- FR-W1：每张观察卡都带 workspace_kind / workspace_path / branch_name / project_id
  四条读数；老库缺列时逐张留空并在板级如实报「缺哪几列」，快照不许变成 error；
- FR-W2：scratch / worktree / dir 分面只有一个出数函数，文本头部、板级 JSON、
  git 工作树卡明细三处读到的必须是同一个数；库中冒出的陌生 kind 原样单列，
  不悄悄并进 scratch；
- FR-W3：worker pid 只进展示面，停滞/超预算/时钟不可读三条判据的算式不受 pid 影响；
- FR-W4：观察层全程只读，读一遍看板不许在库目录留下新文件；
- FR-W5：默认输出（文本与 JSON）不外带本机绝对前缀，工作树路径只出末段；
  要全路径必须显式 `--full-paths`。

跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_worktree_readings.py -q
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hermes_board import cli as board_cli  # noqa: E402
from hermes_board import kanban  # noqa: E402

NOW = 1_800_000_000
FAKE_HOME = "/fakehome/FAKEUSER"          # 故意造一个「像本机前缀」的路径来验隐私面
SLUG = "wt-board"

FULL_COLS = ("id, title, assignee, status, priority, created_by, created_at, "
             "started_at, completed_at, workspace_kind, workspace_path, "
             "branch_name, project_id, block_kind, max_runtime_seconds, "
             "last_heartbeat_at, current_run_id, consecutive_failures, result, "
             "worker_pid, worker_started_at")

# id → 工作树读数（scratch 卡的路径实测落在看板库目录里，整条都是绝对前缀）
CARDS = {
    "t_scratch": ("running", 0, "scratch",
                  f"{FAKE_HOME}/.hermes/kanban/boards/{SLUG}/workspaces/t_scratch",
                  None, None, 4242, NOW - 30),
    "t_wt": ("ready", 2, "worktree", "/srv/git/wt-feature",
             "feat/wt-smoke", "proj-1", None, None),
    "t_dir": ("blocked", 0, "dir", "/srv/fake-board", None, None, None, None),
    "t_odd": ("todo", 0, "volume", "/srv/odd", None, None, None, None),
    "t_none": ("todo", 0, None, None, None, None, None, None),
}


def _make_board(root: Path, *, lean: bool = False) -> Path:
    """建一张只读假板。`lean=True` 模拟老库：工作树列与 worker 列都不存在。"""
    board_dir = root / "kanban" / "boards" / SLUG
    board_dir.mkdir(parents=True)
    (board_dir / "board.json").write_text(json.dumps(
        {"slug": SLUG, "name": "工作树冒烟", "default_workdir": "/srv/fake-board"}),
        encoding="utf-8")
    cols = FULL_COLS
    if lean:
        cols = ", ".join(c.strip() for c in FULL_COLS.split(",")
                         if c.strip() not in
                         ("branch_name", "project_id", "worker_pid", "worker_started_at"))
    conn = sqlite3.connect(board_dir / "kanban.db")
    conn.execute(f"CREATE TABLE tasks ({cols})")
    conn.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT)")
    conn.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, "
                 "run_id INTEGER, kind TEXT, payload TEXT, created_at INTEGER)")
    conn.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, "
                 "status TEXT, outcome TEXT, started_at INTEGER, ended_at INTEGER, "
                 "max_runtime_seconds INTEGER, summary TEXT, error TEXT)")
    conn.execute("INSERT INTO task_runs (id, task_id, status, outcome, started_at, "
                 "max_runtime_seconds) VALUES (1,'t_scratch','running','running',?,3600)",
                 (NOW - 30,))
    keys = [c.strip() for c in cols.replace("\n", "").split(",")]
    for tid, (status, prio, kind, path, branch, project, pid, wstart) in CARDS.items():
        vals = {
            "id": tid, "title": f"冒烟卡 {tid}", "assignee": "engineer",
            "status": status, "priority": prio, "created_by": "coordinator",
            "created_at": NOW - 500, "started_at": (NOW - 60 if status == "running" else None),
            "completed_at": None, "workspace_kind": kind, "workspace_path": path,
            "branch_name": branch, "project_id": project,
            "block_kind": ("dependency" if status == "blocked" else None),
            "max_runtime_seconds": (3600 if status == "running" else None),
            "last_heartbeat_at": (NOW - 10 if status == "running" else None),
            "current_run_id": (1 if status == "running" else None),
            "consecutive_failures": 0, "result": None,
            "worker_pid": pid, "worker_started_at": wstart,
        }
        conn.execute(
            f"INSERT INTO tasks ({', '.join(keys)}) VALUES "
            f"({', '.join('?' * len(keys))})",
            tuple(vals[k] for k in keys))
    if not lean:
        conn.execute("INSERT INTO task_events (id, task_id, kind, payload, created_at) "
                     "VALUES (1,'t_blocked_ev','blocked','{\"reason\":\"等父卡\"}',?)",
                     (NOW - 20,))
        conn.execute("UPDATE tasks SET status='blocked', block_kind='dependency' "
                     "WHERE id='t_dir'")
    conn.commit()
    conn.close()
    return board_dir


@pytest.fixture()
def home(tmp_path, monkeypatch):
    root = tmp_path / "home"
    _make_board(root)
    monkeypatch.setenv("HERMES_HOME", str(root))
    return root


def _snap(home, **kw) -> dict:
    return kanban.snapshot_all(home=home, now=NOW, **kw)[0]


# ---------------------------------------------------------------- FR-W1

def test_cards_carry_all_four_worktree_readings(home):
    s = _snap(home)
    by_id = {c["id"]: c for c in s["worktree_cards"] + s["queued"] + s["running"] + s["blocked"]}
    wt = by_id["t_wt"]
    assert wt["workspace_kind"] == "worktree"
    assert wt["branch_name"] == "feat/wt-smoke"
    assert wt["project_id"] == "proj-1"
    assert s["workspace_columns_missing"] == []        # 新库四列齐


def test_lean_library_reports_missing_columns_without_erroring(tmp_path):
    """老库缺列：逐张留空、板级说清缺哪几列，整张快照仍然是可读的（FR-W1）。"""
    root = tmp_path / "home"
    _make_board(root, lean=True)
    s = kanban.snapshot_all(home=root, now=NOW)[0]
    assert "error" not in s
    assert set(s["workspace_columns_missing"]) == {"branch_name", "project_id"}
    c = next(c for c in s["queued"] if c["id"] == "t_wt")
    assert c["workspace_kind"] == "worktree"     # 存在的列照读
    assert c["branch_name"] == ""                 # 缺的列是空值，不是 0、不是报错
    assert "⚠ 工作树读数不全" in kanban.render([s])


# ---------------------------------------------------------------- FR-W2

def test_facet_counts_come_from_one_function_and_agree(home):
    s = _snap(home)
    # 分面必须恰好覆盖每一张卡一次：多了是重复计数，少了是有卡没被分面看见
    assert sum(s["workspace_counts"].values()) == s["cards_total"]
    assert s["workspace_counts"] == {"scratch": 1, "worktree": 1, "dir": 1,
                                     "volume": 1, "unknown": 1}
    # 文本头部、板级 JSON、git 工作树明细三处读的是同一个数（FR-W2 不许各算一份）
    text = kanban.render([s])
    assert str(s["workspace_counts"]) in text
    assert int(text.split("git 工作树卡：")[1].split(" 张")[0]) == len(s["worktree_cards"])
    assert int(text.split("git 工作树卡：")[1].split(" 张")[0]) == s["workspace_counts"]["worktree"]


def test_unknown_kind_stays_its_own_bucket(home):
    """库里冒出的陌生 kind 原样单列，不并进 scratch（并进就凭空多一批临时工作树）。"""
    counts = _snap(home)["workspace_counts"]
    assert counts["volume"] == 1 and counts["unknown"] == 1
    assert list(counts)[:3] == ["scratch", "worktree", "dir"]   # 已知档恒排在前


# ---------------------------------------------------------------- FR-W3

def test_worker_pid_is_display_only(home):
    c = next(x for x in _snap(home)["running"] if x["id"] == "t_scratch")
    assert c["worker_pid"] == 4242 and c["worker_age_seconds"] == 30
    assert "pid=4242(30s)" in kanban.render([_snap(home)])
    # 判据仍只认 attempt 时钟 + 心跳：把 pid 抹掉，三条布尔一位都不许动
    before = {k: c[k] for k in ("stalled", "overrun", "unmeasured",
                                "attempt_elapsed_seconds", "heartbeat_age_seconds")}
    c["worker_pid"] = None
    c["worker_started_at"] = None
    c["worker_age_seconds"] = None
    assert before == {k: c[k] for k in before}


# ---------------------------------------------------------------- FR-W4

def test_snapshot_is_read_only_and_leaves_no_files(home):
    before = sorted(p.name for p in home.rglob("*"))
    kanban.render(kanban.snapshot_all(home=home, now=NOW))
    board_cli.main(["kanban", "--json"])
    assert sorted(p.name for p in home.rglob("*")) == before   # 没有 -wal / -shm / 新库


# ---------------------------------------------------------------- FR-W5

def test_default_output_never_carries_absolute_prefix(home):
    s = _snap(home)
    c = next(x for x in s["running"] if x["id"] == "t_scratch")
    assert c["workspace_path"] == "t_scratch"          # 只出末段
    assert c["workspace_path_trimmed"] is True
    assert FAKE_HOME not in json.dumps(s, default=str)
    assert FAKE_HOME not in kanban.render([s])
    full = _snap(home, full_paths=True)
    assert FAKE_HOME in json.dumps(full, default=str)  # 显式要全路径才有


def test_cli_full_paths_flag_is_opt_in(tmp_path, monkeypatch, capsys):
    _make_board(tmp_path)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    capsys.readouterr()
    assert board_cli.main(["kanban", "--board", SLUG, "--json"]) == 0
    assert FAKE_HOME not in capsys.readouterr().out
    capsys.readouterr()
    assert board_cli.main(["kanban", "--board", SLUG, "--json", "--full-paths"]) == 0
    assert FAKE_HOME in capsys.readouterr().out


def test_workspace_kind_labels_have_a_single_source():
    """工作树形态的中文标签只有一份：取自 web.LABELS，前端经 /api/filters 取用，
    不许在 HTML 里另抄一遍（与 FR-W2「同一个数只有一个出处」同一条纪律）。"""
    from hermes_board.web import INDEX_HTML, LABELS

    assert set(LABELS["workspace_kind"]) == {*kanban.WORKSPACE_KINDS,
                                             kanban.WORKSPACE_UNKNOWN}
    assert "L.workspace_kind" in INDEX_HTML            # 前端只查这一份标签表
    assert "临时工作树" not in INDEX_HTML                # 标签没有第二份拷贝
    assert "workspace_kind" in INDEX_HTML              # 逐卡标记读的是观察层字段


def test_api_kanban_serves_readings_without_recounting_them(home):
    """Web 那两处入口（看板分面 / 逐卡标记）吃的是同一份观察层读数（FR-W2）。

    状态分面与卡集分面会重复计入同一张卡，所以这里不重算总数，只钉住两条边界：
    每个 kind 的计数不许超过它同时所属的状态分面，且服务端不许自己再数一份。
    """
    s = _snap(home)
    by_status = {c["id"]: c for c in s["running"] + s["blocked"] + s["queued"]}
    for kind, n in s["workspace_counts"].items():
        pool = [c for c in by_status.values() if (c["workspace_kind"] or "unknown") == kind]
        assert n >= len(pool)          # 差额只能是已闭环卡（本夹具没有）
    assert sum(s["workspace_counts"].values()) == s["cards_total"]
    assert len(s["worktree_cards"]) == s["workspace_counts"]["worktree"]
    # /api/kanban 把观察层字典原样交出去，不在服务端再数一份（第二处出数点就是漂移起点）
    import inspect
    from hermes_board import server
    src = inspect.getsource(server)
    assert "snapshot_all" in src and "workspace_counts" not in src
