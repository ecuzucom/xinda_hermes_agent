"""script-档 tick 的去重看板必须与派单看板同源（教训：A 板去重、B 板派单 = 重复派单）。

为什么值得钉一个 subprocess 级用例
    `scripts/agent_loop_tick.py` 是四条战线 cron 的唯一派单入口，它做两件必须一致的事：
    读看板查重（`hermes kanban --board X list`）和经 wrapper 建卡（wrapper 内
    `BOARD="X"` 是硬编码的）。X 一旦来自两个地方（命令行/环境变量 vs wrapper 文件），
    就会出现「在 A 板查不到、往 B 板重复建」——正是每 tick ≤1 卡这条边界要防的踩踏。
    2026-11-05 的修法是把去重看板**从 wrapper 里读回来**，本文件钉的就是这条不变式。

边界
    tmp_path 里造一个假战线（backlog + host wrapper），hermes 与 wrapper 都是桩；
    不碰真实看板、不写 data/logs，也不依赖 ~/.hermes。
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys

import pytest

HUB = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TICK = os.path.join(HUB, "scripts", "agent_loop_tick.py")


def _load():
    spec = importlib.util.spec_from_file_location("tick_under_test", TICK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CARD = {
    "id": "ZZ-01", "objective": "给假战线派一张最小的 auto 卡以验证 tick 的看板一致性",
    "inputs": ["agentops/loop/backlog.yaml"], "constraints": ["不碰真实看板"],
    "acceptance": ["看板出现 [ZZ-01] 卡"], "evidence": ["stub"],
    "risk_level": "auto", "owner": "engineer", "approval": "auto",
    "priority": 50, "depends_on": [], "allowed_paths": ["docs/"],
}


@pytest.fixture()
def front(tmp_path):
    def yaml_inline(value):
        if isinstance(value, list):
            return "[" + ", ".join(json.dumps(v, ensure_ascii=False) for v in value) + "]"
        if isinstance(value, str):
            return value
        return json.dumps(value)

    root = tmp_path / "proj"
    (root / "agentops" / "loop").mkdir(parents=True)
    host = root / "host"
    host.mkdir()
    task = {**CARD, "status": "planned"}
    lines = ['version: "1.0"', 'updated: "2026-11-05"', "scope: demo", "tasks:"]
    for i, (key, value) in enumerate(task.items()):
        lines.append(f"{'  - ' if i == 0 else '    '}{key}: {yaml_inline(value)}")
    (root / "agentops" / "loop" / "backlog.yaml").write_text(
        "\n".join(lines) + "\n", encoding="utf-8")

    probe = tmp_path / "calls.jsonl"
    wrapper = host / "hermes_kanban_submit.sh"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        'BOARD="fake-zy"\n'
        f'printf \'%s\\n\' "$(printf \'%s\' "$*" | tr \'\\n\' \' \')" '
        f'>> "{probe}.wrapper"\n'
        'echo "SUBMITTED task=ZZ-01 assignee=engineer board=$BOARD"\n',
        encoding="utf-8")
    wrapper.chmod(0o755)

    hermes = tmp_path / "hermes"
    running_file = tmp_path / "running.txt"
    running_file.write_text("", encoding="utf-8")
    hermes.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >> "{probe}"\n'
        'board=""; prev=""\n'
        'for a in "$@"; do if [ "$prev" = "--board" ]; then board="$a"; fi; prev="$a"; done\n'
        "case \"$*\" in\n"
        "  *list*) echo '[]' ;;\n"
        f"  *stats*) run=$(awk -v b=\"$board\" '$1==b{{print $2}}' "
        f'"{running_file}"); printf "By status:\\n  triage    0\\n  running   %s\\n" '
        '"${run:-0}" ;;\n'
        "esac\n"
        "exit 0\n",
        encoding="utf-8")
    hermes.chmod(0o755)

    home = tmp_path / "hermes_home"
    (home / "profiles" / "engineer").mkdir(parents=True)
    return {
        "root": str(root),
        "probe": str(probe),
        "running_file": str(running_file),
        "hermes_bin": str(hermes),
        "env": {
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", "/root"),
            "HERMES_HOME": str(home),
            "INSP_HERMES_BIN": str(hermes),
            "INSP_TICK_AUDIT": str(tmp_path / "audit.jsonl"),
            "INSP_TICK_LOCK": str(tmp_path / "tick.lock"),
            "INSP_KANBAN_WRAPPER": str(wrapper),
        },
    }


def _run_tick(front, extra, env_extra=None):
    env = dict(front["env"])
    env.update(env_extra or {})
    argv = [sys.executable, TICK, "--project-root", front["root"],
            "--module-root", HUB] + extra
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                          env=env)
    return proc


def _boards_probed(front):
    """去重查卡（list）读过的看板；stats 探针不计入，它属于在飞闸。"""
    path = front["probe"]
    if not os.path.exists(path):
        return []
    boards = []
    for line in open(path, encoding="utf-8"):
        parts = line.split()
        if "--board" in parts and "list" in parts:
            boards.append(parts[parts.index("--board") + 1])
    return boards


def _audit_rows(front):
    path = front["env"]["INSP_TICK_AUDIT"]
    if not os.path.exists(path):
        return []
    return [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]


def test_wrapper_board_is_read_from_the_wrapper(tmp_path):
    """tick 用 wrapper 里那行硬编码 BOARD 作为去重看板，而不是另一个来源。"""
    tick = _load()
    script = tmp_path / "hermes_kanban_submit.sh"
    script.write_text('#!/usr/bin/env bash\nBOARD="yiye-main"\n', encoding="utf-8")
    assert tick.wrapper_board(str(script)) == "yiye-main"
    script.write_text('#!/usr/bin/env bash\n', encoding="utf-8")
    assert tick.wrapper_board(str(script)) == ""


def test_dedup_board_follows_the_wrapper(front):
    """不显式给 --board 时，去重读的看板必须就是 wrapper 落卡的那张板。

    旧行为：默认沿用 inspect-robot-ws 去重、却往 fake-zy 派单 —— 假战线的同名卡
    每 tick 都会重复建，正是这条边界要防的。
    """
    result = _run_tick(front, [])
    assert result.returncode == 0, result.stdout + result.stderr
    boards = _boards_probed(front)
    assert boards == ["fake-zy"], f"去重读到了 {boards}，而派单落在 wrapper 的 fake-zy"


def test_explicit_board_mismatch_fails_closed(front):
    """显式 --board 与 wrapper 固定板不一致时，宁可一单不发也不能错账。"""
    result = _run_tick(front, ["--board", "other-board"])
    assert result.returncode == 2
    assert "other-board" in result.stderr and "fake-zy" in result.stderr
    assert not _boards_probed(front)
    assert not os.path.exists(front["probe"] + ".wrapper")


def test_explicit_matching_board_is_accepted(front):
    result = _run_tick(front, ["--board", "fake-zy"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert _boards_probed(front) == ["fake-zy"]


def test_registry_boards_are_read_from_the_division_truth_table():
    """看板名以 registry.legion.yaml 为真源；这条断言让「漏了一条战线」当场变红。"""
    tick = _load()
    boards = tick._division_boards(HUB)
    assert boards, "registry.legion.yaml 里没解析出 divisions"
    assert len(boards) == len(set(boards))
    # registry 里每条 division 的 - id: 都要被收进在飞闸的枚举范围
    text = open(os.path.join(HUB, "registry.legion.yaml"), encoding="utf-8").read()
    in_divisions = re.search(r"^divisions\s*:\s*$(.*?)(?=^\S|\Z)", text, re.M | re.S)
    declared = re.findall(r"^\s*-\s+id:\s*(\S+)\s*$", in_divisions.group(1), re.M)
    assert boards == declared, f"闸内 {boards} != registry 声明 {declared}"


def test_board_running_requires_a_running_line(tmp_path):
    """stats 里没有 running 行 → 报错而不是当成 0（缺行多半是输出格式变了）。"""
    tick = _load()
    blind = tmp_path / "hermes"
    blind.write_text('#!/usr/bin/env bash\nprintf "By status:\\n  triage    0\\n"\n',
                     encoding="utf-8")
    blind.chmod(0o755)
    count, err = tick._board_running(str(blind), "b")
    assert count is None and "running" in err
    loud = tmp_path / "hermes2"
    loud.write_text('#!/usr/bin/env bash\nprintf "By status:\\n  running   3\\n"\n',
                    encoding="utf-8")
    loud.chmod(0o755)
    assert tick._board_running(str(loud), "b")[0] == 3


def test_global_inflight_gate_blocks_dispatch(front):
    """本板全空、但别条战线有卡在跑 → 单推理槽被占，本 tick 一张卡都不能派。"""
    tick = _load()
    other = [b for b in tick._division_boards(HUB) if b != "fake-zy"][0]
    with open(front["running_file"], "w", encoding="utf-8") as fh:
        fh.write(f"{other} 1\n")
    result = _run_tick(front, [])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SKIP_GLOBAL_INFLIGHT" in result.stdout
    assert not os.path.exists(front["probe"] + ".wrapper"), "闸拦下了还建卡 = 泄漏"
    rows = [r for r in _audit_rows(front) if r.get("action") == "skip_global_inflight"]
    assert rows and rows[-1]["running"] == 1 and rows[-1]["limit"] == 1
    assert rows[-1]["lanes"] == {other: 1}


def test_gate_counts_only_the_boards_it_probed(front):
    """在飞数来自所有战线板（含本板）之和；本板自己忙也要拦。"""
    with open(front["running_file"], "w", encoding="utf-8") as fh:
        fh.write("fake-zy 2\n")
    result = _run_tick(front, [])
    assert "SKIP_GLOBAL_INFLIGHT" in result.stdout
    rows = [r for r in _audit_rows(front) if r.get("action") == "skip_global_inflight"]
    assert rows[-1]["running"] == 2


def test_all_idle_boards_dispatch(front):
    """所有战线板 running=0 时才放行 —— 证明闸不是「永远拦」。"""
    result = _run_tick(front, [])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SKIP_GLOBAL_INFLIGHT" not in result.stdout
    assert os.path.exists(front["probe"] + ".wrapper")


def test_unreadable_stats_fail_closed(front):
    """任一战线板读不到在飞数就按失败关闭，绝不猜「大概是空的」。"""
    hermes = front["hermes_bin"]
    with open(hermes, "w", encoding="utf-8") as fh:
        fh.write(
            "#!/usr/bin/env bash\n"
            'case "$*" in\n'
            "  *list*) echo '[]' ;;\n"
            "  *stats*) exit 1 ;;\n"
            "esac\n"
            "exit 0\n")
    os.chmod(hermes, 0o755)
    result = _run_tick(front, [])
    assert result.returncode == 1
    assert "失败关闭" in result.stderr
    assert not os.path.exists(front["probe"] + ".wrapper")


def test_front_copy_falls_back_to_ws_root_registry(tmp_path, monkeypatch):
    """战线跑的是 vendored 副本，旁边没有 registry.legion.yaml。

    若只认 module_root，闸就只看得见自己那块板 —— 三条战线同打一张 12GB 卡
    的踩踏照旧发生。所以必须兜底到 WS_ROOT 下的枢纽仓。
    """
    tick = _load()
    hub = tmp_path / "ws" / "hermes-agent"
    hub.mkdir(parents=True)
    (hub / "registry.legion.yaml").write_text(
        'divisions:\n  - id: board-a\n  - id: board-b\n', encoding="utf-8")
    monkeypatch.setenv("WS_ROOT", str(tmp_path / "ws"))
    assert tick._division_boards(str(tmp_path / "front")) == ["board-a", "board-b"]




def test_hermes_bin_survives_cron_path(tmp_path, monkeypatch):
    """cron 的 PATH 只有 /usr/bin:/bin，派单器不能只靠 PATH 找 hermes。

    本机那条 INSP agent-loop-tick 就是这样每次报「找不到 hermes 可执行文件」，
    错误在日志里静默刷了 54 次 —— 派单一去不复返，看起来却像「今天没卡可派」。
    """
    tick = _load()
    fake_home = tmp_path / "home"
    nvm_bin = fake_home / ".nvm/versions/node/v9.9.9/bin"
    nvm_bin.mkdir(parents=True)
    stub = nvm_bin / "hermes"
    stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("INSP_HERMES_BIN", raising=False)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert tick._hermes_bin() == str(stub)


def test_hermes_bin_returns_none_when_truly_absent(tmp_path, monkeypatch):
    """兜底不是「总返回个字符串」：真没有时仍要返回 None，让调用方失败关闭。"""
    tick = _load()
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.delenv("INSP_HERMES_BIN", raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")
    assert tick._hermes_bin() is None
