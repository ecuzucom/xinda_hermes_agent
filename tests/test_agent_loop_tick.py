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
    hermes.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >> "{probe}"\n'
        "case \"$*\" in\n"
        "  *list*) echo '[]' ;;\n"
        "esac\n"
        "exit 0\n",
        encoding="utf-8")
    hermes.chmod(0o755)

    home = tmp_path / "hermes_home"
    (home / "profiles" / "engineer").mkdir(parents=True)
    return {
        "root": str(root),
        "probe": str(probe),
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


def _run_tick(front, extra):
    argv = [sys.executable, TICK, "--project-root", front["root"],
            "--module-root", HUB] + extra
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=120,
                          env=front["env"])
    return proc


def _boards_probed(front):
    path = front["probe"]
    if not os.path.exists(path):
        return []
    boards = []
    for line in open(path, encoding="utf-8"):
        parts = line.split()
        if "--board" in parts:
            boards.append(parts[parts.index("--board") + 1])
    return boards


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
