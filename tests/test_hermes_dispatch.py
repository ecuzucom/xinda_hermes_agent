"""任务卡下发与执行情况查看（hermes_dispatch）。

钉住 docs/14-task-dispatch-and-execution-view.md 的验收判据：
- FR-D2/D3：assignee/标题/正文/预算/看板任何一项越界 → REFUSED、退出码 2、不建卡；
- FR-D4：正文经 --body-file 传递，不进命令串（fake hermes 落 argv 为证）；
- FR-D5：--dry-run 只打印命令，绝不执行；
- FR-D6/D7：每次调用（含被拒）落一行审计 JSONL（只有正文长度与哈希），
  成功回显 SUBMITTED task id 与 TRACK 指引；
- FR-V2/V4：status --card 单卡直查能看到「末次 run」那一层，
  archived 配 timed_out 必须报「未跑成」。

跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_hermes_dispatch.py -q
"""
from __future__ import annotations

import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hermes_dispatch import cli  # noqa: E402

# 观察层的年龄类读数用真实时钟做基准：写死一个未来时刻会让 attempt/心跳变成负数，
# 于是「已跑 120s」这种断言就在测算术而不是测口径
NOW = int(time.time())
_TASK_COLS = ("id, title, body, assignee, status, priority, created_by, created_at, "
              "started_at, completed_at, workspace_kind, workspace_path, branch_name, "
              "project_id, block_kind, max_runtime_seconds, last_heartbeat_at, "
              "current_run_id, consecutive_failures, result, worker_pid, worker_started_at")


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """一张假板 + 假 hermes 可执行 + 独立审计文件；全部走环境变量注入。"""
    board_dir = tmp_path / "kanban" / "boards" / "test-board"
    board_dir.mkdir(parents=True)
    (board_dir / "board.json").write_text(json.dumps(
        {"slug": "test-board", "name": "测试战线",
         "default_workdir": "/srv/fake-board"}), encoding="utf-8")
    conn = sqlite3.connect(board_dir / "kanban.db")
    conn.execute(f"CREATE TABLE tasks ({_TASK_COLS})")
    conn.execute("CREATE TABLE task_links (parent_id TEXT, child_id TEXT)")
    conn.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, "
                 "run_id INTEGER, kind TEXT, payload TEXT, created_at INTEGER)")
    conn.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, "
                 "status TEXT, outcome TEXT, started_at INTEGER, ended_at INTEGER, "
                 "max_runtime_seconds INTEGER, summary TEXT, error TEXT)")
    conn.execute(
        f"INSERT INTO tasks ({_TASK_COLS}) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("t_arch_dead", "P0-2 只读诊断（跑挂了归档）", "body", "architect", "archived",
         0, "coordinator", NOW - 4000, NOW - 3900, NOW - 3000, "dir", "/tmp", None,
         None, None, 1200, None, None, 0, None, None, None))
    # 一张正在 git 工作树上跑的卡：FR-W1 四条读数与 FR-W3 的 worker 事实都要出得来
    conn.execute(
        f"INSERT INTO tasks ({_TASK_COLS}) VALUES "
        "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("t_wt_run", "FR-W 冒烟：工作树里的执行卡", "body", "engineer", "running",
         2, "coordinator", NOW - 600, NOW - 300, None, "worktree",
         "/fakehome/FAKEUSER/wt/t_wt_run", "feat/wt-smoke", "proj-1", None,
         3600, NOW - 10, 12, 0, None, 4242, NOW - 30))
    conn.execute(
        "INSERT INTO task_runs (id, task_id, status, outcome, started_at, ended_at, "
        "max_runtime_seconds, summary, error) VALUES (?,?,?,?,?,?,?,?,?)",
        (11, "t_arch_dead", "timed_out", "timed_out", NOW - 3900, NOW - 3000, 1200,
         None, "超预算被 kill"))
    conn.execute(
        "INSERT INTO task_runs (id, task_id, status, outcome, started_at, ended_at, "
        "max_runtime_seconds, summary, error) VALUES (?,?,?,?,?,?,?,?,?)",
        (12, "t_wt_run", "running", "running", NOW - 120, None, 3600, None, None))
    conn.commit()
    conn.close()

    fake = tmp_path / "hermes"
    argv_log = tmp_path / "argv.json"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"open({str(argv_log)!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
        'print(json.dumps({"id": "t_new"}))\n', encoding="utf-8")
    fake.chmod(0o755)

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_DISPATCH_BIN", str(fake))
    monkeypatch.setenv("HERMES_DISPATCH_AUDIT", str(tmp_path / "audit.jsonl"))
    return SimpleNamespace(dir=tmp_path, argv_log=argv_log)


def _audit_lines(home) -> list[dict]:
    path = home.dir / "audit.jsonl"
    if not path.is_file():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l]


def _submit(home, *extra):
    return cli.main(["submit", "--board", "test-board", "--assignee", "engineer",
                     "--title", "FC-99：下发链路冒烟", *extra])


def test_dry_run_prints_command_and_never_executes(home, capsys):
    capsys.readouterr()
    assert _submit(home, "--body", "只做冒烟", "--dry-run") == 0
    out = capsys.readouterr().out
    assert out.startswith("DRY_RUN")
    assert "kanban" in out and "--board" in out and "create" in out
    assert not home.argv_log.exists()          # fake hermes 根本没被跑
    entry = _audit_lines(home)[-1]
    assert entry["dry_run"] is True and entry["rc"] == 0
    assert entry["board"] == "test-board"


def test_submit_success_audits_and_reports_task_id(home, capsys):
    assert _submit(home, "--body", "正文内容") == 0
    out = capsys.readouterr().out
    assert "SUBMITTED task=t_new assignee=engineer board=test-board" in out
    assert "TRACK:" in out and "--card t_new" in out
    argv = json.loads(home.argv_log.read_text(encoding="utf-8"))
    assert argv[:6] == ["kanban", "--board", "test-board", "create",
                        "--assignee", "engineer"]
    # FR-D4：正文只以 --body-file 进命令，标题在 `--` 之后作为独立参数
    assert "--body-file" in argv and "正文内容" not in " ".join(argv)
    assert argv[-2:] == ["--", "FC-99：下发链路冒烟"]
    assert "dir:/srv/fake-board" in argv       # 缺省 workspace 取自 board.json
    entry = _audit_lines(home)[-1]
    assert entry["task_id"] == "t_new" and entry["rc"] == 0
    assert entry["source"] == "inline"
    assert entry["body_bytes"] == len("正文内容".encode("utf-8"))
    assert len(entry["body_sha"]) == 12


def test_refused_paths_exit_2_and_never_execute(home, capsys):
    capsys.readouterr()
    cases = [
        (["submit", "--board", "no-such-board", "--assignee", "engineer",
          "--title", "x"], "看板不存在"),
        (["submit", "--board", "test-board", "--assignee", "hacker",
          "--title", "x"], "assignee 不在白名单"),
        (["submit", "--board", "test-board", "--assignee", "engineer",
          "--title", "x" * 300], "超过"),
        (["submit", "--board", "test-board", "--assignee", "engineer",
          "--title", "-rf 坏标题"], "单行"),
        (["submit", "--board", "test-board", "--assignee", "engineer",
          "--title", "x", "--body", "y" * (16 * 1024 + 1)], "16384"),
        (["submit", "--board", "test-board", "--assignee", "engineer",
          "--title", "x", "--max-runtime", "30"], "max-runtime"),
        (["submit", "--board", "test-board", "--assignee", "engineer",
          "--title", "x", "--max-retries", "9"], "max-retries"),
        # created-by 也是进卡片与审计的自由串，与 --title 同样须受控（FR-D2 对称面）。
        # 用 --opt=value 形式：裸 `--created-by -x` 会被 argparse 当成缺参数先拒掉，
        # 根本走不到本包的白名单（那条路径另说，见 README/审计口径）。
        (["submit", "--board", "test-board", "--assignee", "engineer",
          "--title", "x", "--created-by=-x"], "created-by"),
        (["submit", "--board", "test-board", "--assignee", "engineer",
          "--title", "x", "--created-by="], "created-by"),
        (["submit", "--board", "test-board", "--assignee", "engineer",
          "--title", "x", "--created-by=" + "c" * 65], "64"),
        (["submit", "--board", "test-board", "--assignee", "engineer",
          "--title", "x", "--created-by=open\nclaw"], "created-by"),
    ]
    for argv, needle in cases:
        assert cli.main(argv) == 2, argv
        err = capsys.readouterr().err
        assert err.startswith("REFUSED:"), (argv, err)
        assert needle in err, (argv, err)
    assert not home.argv_log.exists()
    assert len(_audit_lines(home)) == len(cases)
    assert all(e["rc"] == 2 for e in _audit_lines(home))   # 被拒的也要留痕（FR-D6）


def test_parse_rejections_are_refused_and_audited(home, capsys):
    """argparse 层面的拒绝也要 REFUSED + 落一行审计（FR-D6「每次调用，含被拒的」）。

    默认实现只打 usage 并 exit 2：既不写 REFUSED 也不留痕，被拒的调用于是从
    审计面上消失（2026-11-06 实测裸 `--created-by -x` 走的就是这条路）。
    退出码仍是 2，与 §3「2 被参数/白名单拒绝」同一档。
    """
    capsys.readouterr()
    cases = [
        # 值形似选项：argparse 直接拒，本包的白名单根本没机会跑
        ["submit", "--board", "test-board", "--assignee", "engineer",
         "--title", "x", "--created-by", "-x"],
        ["submit", "--board", "test-board", "--assignee", "engineer"],   # 缺 --title
        ["submit", "--board", "test-board", "--assignee", "engineer",
         "--title", "x", "--max-runtime", "abc"],                        # 非整数
        ["submit", "--board", "test-board", "--assignee", "engineer",
         "--title", "x", "--wat"],                                       # 未知选项
    ]
    for argv in cases:
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert exc.value.code == 2, argv
        err = capsys.readouterr().err
        assert err.startswith("REFUSED:"), (argv, err)
    assert not home.argv_log.exists()                 # 依旧不碰 hermes
    entries = [e for e in _audit_lines(home) if e.get("stage") == "parse"]
    assert len(entries) == len(cases)
    assert all(e["rc"] == 2 for e in entries)
    assert all(e.get("board") is None for e in entries)   # 没解析出板，就如实留空


def test_body_file_symlink_is_refused(home, capsys):
    real = home.dir / "real.txt"
    real.write_text("正文", encoding="utf-8")
    link = home.dir / "link.txt"
    link.symlink_to(real)
    capsys.readouterr()
    assert _submit(home, "--body-file", str(link)) == 2
    assert "REFUSED:" in capsys.readouterr().err
    assert not home.argv_log.exists()


def test_status_card_shows_run_fact_not_just_status(home, capsys):
    """FR-V2/V4：status 单卡直查必须把「末次 run」摆在 status 旁边。"""
    capsys.readouterr()
    assert cli.main(["status", "--board", "test-board", "--card", "t_arch_dead"]) == 0
    out = capsys.readouterr().out
    assert "archived" in out
    assert "末次 run=timed_out" in out and "未跑成" in out

    assert cli.main(["status", "--board", "test-board", "--card", "t_arch_dead",
                     "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["closed_unfinished"] is True
    assert doc["last_run_outcome"] == "timed_out"
    assert doc["board"] == "test-board"


def test_status_missing_card_exits_1(home, capsys):
    capsys.readouterr()
    assert cli.main(["status", "--board", "test-board", "--card", "t_ghost"]) == 1
    assert "NOT_FOUND" in capsys.readouterr().err


# ─────────────────────────────────────────────────────────────────────────────
# FR-D8 工作树启动参数 / FR-D10 控制 / FR-D11 调整
# ─────────────────────────────────────────────────────────────────────────────

def _argv(home) -> list[str]:
    return json.loads(home.argv_log.read_text(encoding="utf-8"))


def test_submit_accepts_the_four_workspace_forms(home, capsys):
    """`hermes kanban create --workspace` 的四种入参都收，且原样传给上游（FR-W 启动面）。"""
    for ws, expect in (("scratch", "scratch"),
                       ("worktree", "worktree"),
                       ("worktree:/srv/git/wt/a", "worktree:/srv/git/wt/a"),
                       ("dir:/srv/elsewhere", "dir:/srv/elsewhere")):
        home.argv_log.unlink(missing_ok=True)
        capsys.readouterr()
        assert _submit(home, "--workspace", ws) == 0, ws
        argv = _argv(home)
        assert argv[argv.index("--workspace") + 1] == expect
        assert "WORKSPACE" in capsys.readouterr().out


def test_default_workspace_is_unchanged(home, capsys):
    """不给 --workspace 时沿用看板 default_workdir（docs/18 §6：改缺省属行为变更，未做）。"""
    assert _submit(home, "--title", "缺省工作树") == 0
    assert "dir:/srv/fake-board" in _argv(home)


def test_workspace_whitelist_refuses_unknown_shape(home, capsys):
    capsys.readouterr()
    for bad in ("bogus", "worktree:/a\n/b", "dir:", "scratch:extra"):
        assert _submit(home, "--workspace", bad) == 2, bad
        err = capsys.readouterr().err
        assert err.startswith("REFUSED:") and "--workspace" in err, (bad, err)
    assert not home.argv_log.exists()            # 被拒的绝不碰上游


def test_branch_and_project_only_pair_with_worktree(home, capsys):
    capsys.readouterr()
    assert _submit(home, "--workspace", "dir:/srv/x", "--branch", "feat/a") == 2
    assert "--branch 只与 worktree" in capsys.readouterr().err
    assert _submit(home, "--branch", "feat/a") == 2      # 缺省工作树是 dir，不配分支
    assert "须显式给 --workspace" in capsys.readouterr().err
    assert not home.argv_log.exists()

    capsys.readouterr()
    assert _submit(home, "--workspace", "worktree", "--branch", "feat/a",
                   "--project", "42") == 0
    argv = _argv(home)
    assert argv[argv.index("--branch") + 1] == "feat/a"
    assert argv[argv.index("--project") + 1] == "42"


def test_priority_maps_to_the_board_tiebreaker(home, capsys):
    """FR-P3：卡面 0..100 压成看板实际在用的档位再透传，且带成几档必须说出来。"""
    capsys.readouterr()
    assert _submit(home, "--priority", "90") == 0
    argv = _argv(home)
    assert argv[argv.index("--priority") + 1] == "2"
    out = capsys.readouterr().out
    assert "PRIORITY 卡面=90 → 看板 tiebreaker=2" in out

    home.argv_log.unlink()
    capsys.readouterr()
    assert _submit(home, "--priority", "50") == 0
    assert _argv(home)[_argv(home).index("--priority") + 1] == "1"
    home.argv_log.unlink()
    capsys.readouterr()
    assert _submit(home, "--priority", "10") == 0
    assert _argv(home)[_argv(home).index("--priority") + 1] == "0"
    home.argv_log.unlink()
    capsys.readouterr()
    assert _submit(home) == 0
    assert "--priority" not in _argv(home)               # 未指定就不带，让看板按缺省排
    assert "PRIORITY 未指定" in capsys.readouterr().out


def test_priority_out_of_domain_is_refused(home, capsys):
    capsys.readouterr()
    for bad in ("200", "-1"):
        assert _submit(home, "--priority", bad) == 2
        err = capsys.readouterr().err
        assert err.startswith("REFUSED:") and "--priority" in err, bad
    assert not home.argv_log.exists()


def test_parents_are_capped_and_validated(home, capsys):
    capsys.readouterr()
    assert _submit(home, *sum([["--parent", f"t_{i}"] for i in range(9)], [])) == 2
    assert "--parent 最多" in capsys.readouterr().err
    assert not home.argv_log.exists()

    # 值形似选项：argparse 先拒，走的是 parse 层那条路（见 test_parse_rejections…）
    capsys.readouterr()
    with pytest.raises(SystemExit):
        _submit(home, "--parent", "-rf")
    assert "REFUSED:" in capsys.readouterr().err
    assert not home.argv_log.exists()

    capsys.readouterr()
    assert _submit(home, "--parent", "t_1", "--parent", "t_2") == 0
    argv = _argv(home)
    assert argv.count("--parent") == 2 and "t_1" in argv and "t_2" in argv


def test_submit_audit_records_worktree_and_priority(home):
    assert _submit(home, "--workspace", "worktree", "--priority", "88") == 0
    entry = _audit_lines(home)[-1]
    assert entry["stage"] == "submit" and entry["verb"] == "create"
    assert entry["workspace"] == "worktree"
    assert entry["declared_priority"] == 88 and entry["board_priority"] == 2


def test_runtime_default_covers_the_measured_completed_runs(home, capsys):
    """缺省时限有实测依据：四板 17 次 completed run 的分布是 p25=136s / 中位=648s /
    p75=2650s / p90=5369s，旧缺省 900s 只覆盖 59% 的历史成功 run——**缺省本身在制造
    超时型 blocked**（2026-11-07 调度停摆复盘），所以缺省位取 1800s（覆盖 65%）。"""
    assert cli.RUNTIME_DEFAULT == 1800, cli.RUNTIME_DEFAULT
    capsys.readouterr()
    assert _submit(home) == 0
    argv = _argv(home)
    assert argv[argv.index("--max-runtime") + 1] == "1800"
    assert _audit_lines(home)[-1]["max_runtime"] == 1800


def _control(home, verb, *extra):
    return cli.main(["control", "--board", "test-board", verb, *extra])


def test_control_verbs_are_a_whitelist(home, capsys):
    """只代理看板既有的生命周期子命令；dispatch/daemon/create 一类不从这里暴露。"""
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.main(["control", "--board", "test-board", "daemon", "--task", "t_1"])
    assert "REFUSED:" in capsys.readouterr().err
    assert not home.argv_log.exists()
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.main(["control", "--board", "test-board", "dispatch", "--task", "t_1"])
    assert "REFUSED:" in capsys.readouterr().err
    assert not home.argv_log.exists()
    assert _control(home, "start") == 2                 # 没有 --task
    assert "REFUSED:" in capsys.readouterr().err
    for verb in cli.CONTROL_VERBS:
        assert verb in {"start", "pause", "block", "resume", "release", "stop",
                        "finish", "move", "link", "unlink"}, verb


def test_control_maps_each_verb_to_the_upstream_subcommand(home, capsys):
    capsys.readouterr()
    assert _control(home, "start", "--task", "t_1", "--reason", "父卡已闭环") == 0
    argv = _argv(home)
    assert argv[:4] == ["kanban", "--board", "test-board", "promote"]
    assert argv[4:] == ["t_1", "父卡已闭环"]            # 理由走位置参，不进命令串

    for verb, sub, extra in (("resume", "unblock", ()),
                             ("release", "reclaim", ()),
                             ("finish", "complete", ()),
                             ("stop", "archive", ())):
        home.argv_log.unlink()
        capsys.readouterr()
        assert _control(home, verb, "--task", "t_1", *extra) == 0, verb
        argv = _argv(home)
        assert argv[3] == sub, verb
        assert "t_1" in argv[4:]


def test_control_stop_never_physically_deletes(home, capsys):
    """归档是本包能做到的最重动作；--rm（物理删除）属人类档，不从派单面暴露。"""
    capsys.readouterr()
    assert _control(home, "stop", "--task", "t_1", "--task", "t_2") == 0
    argv = _argv(home)
    assert "--rm" not in argv and "rm" not in argv[3]
    assert argv.count("t_1") == 1 and "t_2" in argv     # bulk 形状一次多张


def test_control_single_card_verbs_refuse_bundles(home, capsys):
    capsys.readouterr()
    assert _control(home, "release", "--task", "t_1", "--task", "t_2") == 2
    assert "单卡动词" in capsys.readouterr().err
    assert _control(home, "start", "--task", "t_1", "--task", "t_2") == 2
    assert "一次一张卡" in capsys.readouterr().err
    assert not home.argv_log.exists()


def test_control_move_requires_a_target_profile(home, capsys):
    capsys.readouterr()
    assert _control(home, "move", "--task", "t_1") == 2
    assert "REFUSED:" in capsys.readouterr().err
    capsys.readouterr()
    with pytest.raises(SystemExit):            # --assignee -rf 在 parse 层就被挡
        _control(home, "move", "--task", "t_1", "--assignee", "-rf")
    assert "REFUSED:" in capsys.readouterr().err
    assert _control(home, "move", "--task", "t_1", "--assignee", "none") == 2
    assert "解派" in capsys.readouterr().err
    assert not home.argv_log.exists()

    capsys.readouterr()
    assert _control(home, "move", "--task", "t_1", "--assignee", "reviewer") == 0
    argv = _argv(home)
    assert argv[:4] == ["kanban", "--board", "test-board", "reassign"]
    assert argv[4:] == ["--reason", "reviewer"][:0] + ["t_1", "reviewer"]


def test_control_link_and_unlink_take_the_edge_shape(home, capsys):
    """取卡顺序交给看板结构：link/unlink 拼两个位置参，父在前、子在后（FR-D12）。"""
    capsys.readouterr()
    assert _control(home, "link", "--task", "t_parent", "--task", "t_child",
                    "--reason", "同树单写者") == 0
    argv = _argv(home)
    assert argv[:4] == ["kanban", "--board", "test-board", "link"]
    assert argv[4:] == ["t_parent", "t_child"]
    assert not [a for a in argv if "单写者" in a]        # 上游不收理由，不进命令串
    assert "NOTE:" in capsys.readouterr().err            # 不收理由必须打话，不静默丢
    entry = _audit_lines(home)[-1]
    assert entry["verb"] == "link" and entry["tasks"] == ["t_parent", "t_child"]
    assert entry["reason"] == "同树单写者"                # 但审计要留痕

    capsys.readouterr()
    assert _control(home, "unlink", "--task", "t_parent", "--task", "t_child") == 0
    assert _argv(home)[3] == "unlink"
    assert "NOTE:" not in capsys.readouterr().err        # 没给理由就不打话

    capsys.readouterr()
    home.argv_log.unlink()
    assert _control(home, "link", "--task", "t_only") == 2
    assert "正好两张" in capsys.readouterr().err
    assert _control(home, "link", "--task", "t_a", "--task", "t_b", "--task", "t_c") == 2
    assert not home.argv_log.exists()                    # 被拒不碰看板


def test_control_records_the_reason_in_audit(home, capsys):
    """理由是每卡生命周期记录：每个动词的 --reason 都落审计（FR-D10）。"""
    capsys.readouterr()
    for verb, extra in (("start", ("--task", "t_1")),
                        ("pause", ("--task", "t_1")),
                        ("block", ("--task", "t_1", "--block-kind", "dependency"))):
        assert _control(home, verb, *extra, "--reason", "父卡未闭环") == 0, verb
        assert "reason=父卡未闭环" in capsys.readouterr().out, verb
        entry = _audit_lines(home)[-1]
        assert entry["verb"] == verb and entry["reason"] == "父卡未闭环", verb
    assert _control(home, "start", "--task", "t_1") == 0
    assert _audit_lines(home)[-1]["reason"] == ""        # 没给理由就是空，不留 null


def test_control_block_carries_kind(home, capsys):
    capsys.readouterr()
    assert _control(home, "block", "--task", "t_1", "--reason", "等父卡",
                    "--block-kind", "dependency") == 0
    argv = _argv(home)
    assert argv[3] == "block" and "--kind" in argv
    assert argv[argv.index("--kind") + 1] == "dependency"


def test_control_dry_run_does_not_execute(home, capsys):
    capsys.readouterr()
    assert _control(home, "start", "--task", "t_1", "--dry-run") == 0
    assert capsys.readouterr().out.startswith("DRY_RUN")
    assert not home.argv_log.exists()
    entry = _audit_lines(home)[-1]
    assert entry["stage"] == "control" and entry["verb"] == "start"
    assert entry["tasks"] == ["t_1"] and entry["dry_run"] is True


def _adjust(home, *extra):
    return cli.main(["adjust", "--board", "test-board", "--task", "t_1", *extra])


def test_adjust_edits_fields_and_nags_model_separately(home, capsys):
    """FR-D11：改卡面走 `edit`，钉模型走 `set-model`，两条命令都从同一次调用发出。"""
    capsys.readouterr()
    assert _adjust(home, "--title", "改后的标题", "--priority", "95") == 0
    argv = _argv(home)
    assert argv[:4] == ["kanban", "--board", "test-board", "edit"]
    assert argv[4] == "t_1"
    assert argv[argv.index("--priority") + 1] == "2"    # 沿用同一映射
    out = capsys.readouterr().out
    assert "ADJUSTED task=t_1" in out
    assert "PRIORITY 卡面=95 → 看板 tiebreaker=2" in out

    capsys.readouterr()
    assert _adjust(home, "--model", "none") == 0
    argv = _argv(home)
    assert argv[:4] == ["kanban", "--board", "test-board", "set-model"]
    assert argv[4:6] == ["t_1", "none"]
    entry = _audit_lines(home)[-1]
    assert entry["stage"] == "adjust" and entry["verb"] == "edit"


def test_adjust_refuses_empty_and_bad_input(home, capsys):
    capsys.readouterr()
    assert _adjust(home) == 2                            # 一个字段都没给
    assert "没有任何要调整的字段" in capsys.readouterr().err
    assert _adjust(home, "--priority", "999") == 2
    assert _adjust(home, "--body", "正文", "--body-file", str(home.dir / "argv.json")) == 2
    assert not home.argv_log.exists()


def test_status_reports_worktree_and_priority_drift(home, capsys):
    """FR-W1/W3/W5 + FR-P4：单卡直查要说清工作树、worker 事实，以及声明与看板是否漂移。"""
    assert _submit(home, "--workspace", "dir:/srv/fake-board", "--priority", "90") == 0
    capsys.readouterr()
    assert cli.main(["status", "--board", "test-board", "--card", "t_wt_run"]) == 0
    out = capsys.readouterr().out
    assert "工作树=worktree" in out and "分支=feat/wt-smoke" in out
    assert "项目=proj-1" in out
    assert "/fakehome/FAKEUSER" not in out                   # 默认不外带本机绝对前缀（FR-W5）
    assert "路径=t_wt_run" in out                        # 只出末段
    assert "worker pid=4242" in out                      # 只展示，不参与判据
    assert re.search(r"attempt=1[0-9]{1,2}s/3600s（时钟源=task_runs）", out)
    assert "急迫度 看板=2" in out                        # 台账里没有这张卡的派单记录
    assert "无从对照" in out


def test_priority_drift_is_reported_and_never_rewritten(home, capsys):
    """FR-P4：声明侧与看板事实并排摆出，漂移只播报、不自动仲裁改写。"""
    assert cli.main(["adjust", "--board", "test-board", "--task", "t_wt_run",
                     "--priority", "20"]) == 0          # 20 → tiebreaker 0，看板是 2
    home.argv_log.unlink()                               # 观察面绝不能再碰上游
    capsys.readouterr()
    assert cli.main(["status", "--board", "test-board", "--card", "t_wt_run"]) == 0
    out = capsys.readouterr().out
    assert "急迫度 声明=20 → 看板=2 ⇒ 漂移" in out
    assert not home.argv_log.exists()
    assert _audit_lines(home)[-1]["declared_priority"] == 20

    assert cli.main(["adjust", "--board", "test-board", "--task", "t_wt_run",
                     "--priority", "90"]) == 0          # 90 → tiebreaker 2，与看板一致
    capsys.readouterr()
    assert cli.main(["status", "--board", "test-board", "--card", "t_wt_run"]) == 0
    assert "急迫度 声明=90 → 看板=2 ⇒ 一致" in capsys.readouterr().out


def test_priority_echo_wordings_are_distinct(capsys):
    """FR-P3 的三种回显各说一件事，不许含糊成「带过去了」（未透传那一档尤其要说破）。"""
    capsys.readouterr()
    cli._echo_priority(None, None)
    assert "PRIORITY 未指定" in capsys.readouterr().out
    cli._echo_priority(5, None)
    assert "PRIORITY 未透传 —— 卡面写了 5，看板上没有对应读数" in capsys.readouterr().out
    cli._echo_priority(5, 0)
    assert "PRIORITY 卡面=5 → 看板 tiebreaker=0" in capsys.readouterr().out


def test_card_priority_tier_is_monotonic_within_each_dialect():
    """映射本身：压到看板在用的 0/1/2 三档，边界各有归宿。

    单调性只声明**同方言内**成立：v2 的 0..9 与 v1 的 10..100 共用一个整数面，
    v1 的 10..39 压出来比 v2 的 5..9 还低一档 —— 这正是 docs/02 要先定域（FR-P1）
    的量纲冲突，映射不许假装它不存在。
    """
    assert [cli.card_priority_tier(v) for v in (0, 3, 4, 7, 8, 9)] == [0, 0, 1, 1, 2, 2]
    assert [cli.card_priority_tier(v) for v in (10, 39, 40, 79, 80, 100)] == \
           [0, 0, 1, 1, 2, 2]
    for lo, hi in ((0, 9), (10, 100)):
        assert all(cli.card_priority_tier(a) <= cli.card_priority_tier(a + 1)
                   for a in range(lo, hi))
