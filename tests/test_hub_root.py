"""`FC-38`：hub 根必须由 `AGENTOPS_HUB` 显式钉住，写入口在「只能由本文件回推」时失败关闭。

判据面（全部 2026-11-06 实测，命令见 `docs/12` §12.3）：两侧 `hub_root()` 是同一段码，
问题在**缺省值**——不带 env 时站在哪个检出就回推出哪个根，而两个根的 `projects.yaml`
内容不同（本仓三条战线 `enabled: false`；部署面两条 `enabled: true`）。
于是同一条 `python3 -m agentops_hub.loop …` 会静默落到两个不同控制面，
`plan.load()` 只会「成功」，不会给出任何报警。

本文件只钉三件事：① 根的来源可被区分（env 对 derived）；② 写入口在 derived 时拒绝；
③ 只读入口不受影响（否则「体检」也一起废掉，等于把修复变成新故障）。
"""
import os
import sys

import pytest
import yaml

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from agentops_hub import loop as loop_mod  # noqa: E402
from agentops_hub import plan, util  # noqa: E402

def _backlog(tmp_path):
    """台账夹具按 hub 自己的行式写：`plan.set_status` 是行级改，认的是
    `^  - id: <tid>$` 与 `^    status: <s>$`（`safe_dump` 默认把序列项顶格，
    那种写法在这里等于「找不到任务」，会把夹具自身的错报成闸的错）。"""
    path = tmp_path / "backlog.yaml"
    path.write_text(
        "version: \"1.0\"\n"
        "updated: \"2026-11-06\"\n"
        "project: demo\n"
        "tasks:\n"
        "  - id: T-ROOT-01\n"
        "    objective: 夹具卡，只为验证写入口有没有被闸挡住\n"
        "    risk_level: auto\n"
        "    owner: engineer\n"
        "    status: backlog\n"
        "    approval: none\n"
        "    priority: 5\n"
        "    depends_on: []\n"
        "    inputs: [夹具]\n"
        "    constraints: [夹具]\n"
        "    acceptance: [夹具]\n"
        "    evidence: [夹具]\n"
        "    allowed_paths: [tests/]\n",
        encoding="utf-8")
    return path


def test_hub_source_distinguishes_pinned_from_derived(tmp_path, monkeypatch):
    """根的来源必须是可判定的两个值之一——「有 env 但为空」要算没钉住。"""
    monkeypatch.setenv("AGENTOPS_HUB", str(tmp_path))
    assert util.hub_source() == "env"
    assert util.hub_root() == os.path.abspath(str(tmp_path))

    monkeypatch.delenv("AGENTOPS_HUB", raising=False)
    assert util.hub_source() == "derived"
    # derived 的语义是「由本文件位置回推」，它一定等于本仓根，与 CWD 无关
    assert util.hub_root() == os.path.abspath(
        os.path.join(os.path.dirname(util.__file__), ".."))

    monkeypatch.setenv("AGENTOPS_HUB", "")
    assert util.hub_source() == "derived", "空串 env 被当成钉住 = 假显式"


def test_require_explicit_hub_fails_closed_when_derived(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENTOPS_HUB", raising=False)
    with pytest.raises(util.HubRootUnpinned) as exc:
        util.require_explicit_hub("写台账")
    msg = str(exc.value)
    assert "HUB_ROOT_UNPINNED" in msg, msg
    assert util.hub_root() in msg, "拒绝原因里必须给出它本来会落到哪个根"
    assert "AGENTOPS_HUB" in msg, "必须给出钉住根的那一条动作"

    monkeypatch.setenv("AGENTOPS_HUB", str(tmp_path))
    assert util.require_explicit_hub("写台账") == os.path.abspath(str(tmp_path))


def test_plan_set_refuses_without_pinned_root_and_leaves_file_untouched(
        tmp_path, monkeypatch, capsys):
    """写入口是本卡的靶心：不显式钉根就不写，且**文件字节不变**。"""
    monkeypatch.delenv("AGENTOPS_HUB", raising=False)
    path = _backlog(tmp_path)
    before = path.read_bytes()

    rc = plan.main(["--file", str(path), "--set", "T-ROOT-01:planned"])
    assert rc != 0, "derived 根下 --set 竟然放行 = 闸是空的"
    assert path.read_bytes() == before, "拒绝却已经改了台账（半截写）"
    assert "HUB_ROOT_UNPINNED" in capsys.readouterr().err


def test_plan_set_works_when_root_is_pinned(tmp_path, monkeypatch, capsys):
    """反面：显式钉住后必须放行，否则这条闸只是把写路径整个杀掉。"""
    monkeypatch.setenv("AGENTOPS_HUB", str(tmp_path))
    path = _backlog(tmp_path)

    rc = plan.main(["--file", str(path), "--set", "T-ROOT-01:planned"])
    assert rc == 0, capsys.readouterr().out
    got = yaml.safe_load(path.read_text(encoding="utf-8"))["tasks"][0]["status"]
    assert got == "planned"


def test_loop_execution_refuses_without_pinned_root(monkeypatch, tmp_path, capsys):
    """执行轮会建 order、改状态、写 `state/last_*.json` ⇒ 与 `--set` 同规矩。"""
    monkeypatch.delenv("AGENTOPS_HUB", raising=False)
    monkeypatch.setattr(util, "STATE", str(tmp_path / "state"))
    rc = loop_mod.main(["--project", "demo"])
    assert rc != 0
    assert "HUB_ROOT_UNPINNED" in capsys.readouterr().err
    assert not (tmp_path / "state").exists(), "拒绝之前就已经把 state 目录建出来了"


def test_readonly_paths_still_work_without_env(tmp_path, monkeypatch, capsys):
    """只读不许被闸牵连：体检/列表/选卡在人工会话里本来就该能跑。"""
    monkeypatch.delenv("AGENTOPS_HUB", raising=False)
    path = _backlog(tmp_path)
    assert plan.main(["--file", str(path), "--check"]) == 0
    assert plan.main(["--file", str(path), "--next"]) == 0
    assert plan.main(["--file", str(path), "--list"]) == 0
