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
    # 去重读到的看板卡（list --json）。默认空板；要造"已有卡"的测试往这里写。
    list_file = tmp_path / "list.json"
    list_file.write_text("[]", encoding="utf-8")
    hermes.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >> "{probe}"\n'
        'board=""; prev=""\n'
        'for a in "$@"; do if [ "$prev" = "--board" ]; then board="$a"; fi; prev="$a"; done\n'
        "case \"$*\" in\n"
        f'  *list*) cat "{list_file}" ;;\n'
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
        "list_file": str(list_file),
        "backlog": str(root / "agentops" / "loop" / "backlog.yaml"),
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


def _read_bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def _copy_alignment(truth, copies):
    """真源 vs 执行点副本的逐字节对账，返回 (分叉清单, 缺件清单)。

    为什么这条要存在（HC-37）：inspect 战线的 vendored 副本被就地手改成
    `select_next(data, max_risk="confirm", profile=profile)`，而 `profile` 要到选卡
    之后才由 owner 反推 ⇒ 每轮 cron tick 崩在 UnboundLocalError，日志里静默刷了 38 次；
    同期 `legion_preflight` 全程 PREFLIGHT_OK、枢纽真源与另三处副本一字未变。
    「四执行点同 md5」在 HC-30/HC-31 只是散文，没有门禁复算，所以分叉能活下来。
    """
    truth_bytes = _read_bytes(truth)
    diverged, missing = [], []
    for path in copies:
        if not os.path.isfile(path):
            missing.append(path)
        elif _read_bytes(path) != truth_bytes:
            diverged.append(path)
    return diverged, missing


def _registry_repos(ws_root):
    """registry.legion.yaml 每条战线的 repo（`<ws>` 展开，全角括号后是散文，截掉）。

    与 `scripts/legion_check.py::expand` 同口径；这里只取 repo 一行，免得为了拿路径
    把整个对账脚本 import 进来。
    """
    repos = []
    with open(os.path.join(HUB, "registry.legion.yaml"), encoding="utf-8") as fh:
        for line in fh:
            matched = re.match(r'^\s*repo:\s*"?([^"\n]+?)"?\s*$', line)
            if matched:
                repos.append(
                    matched.group(1).replace("<ws>", ws_root).split("（")[0].strip())
    return repos


def test_diverged_vendored_copy_is_named_not_ignored(tmp_path):
    """牙齿用例：HC-37 的原始断口当夹具，分叉必须被点名，缺件与分叉不许混成一桶。"""
    truth = tmp_path / "hub" / "scripts" / "agent_loop_tick.py"
    truth.parent.mkdir(parents=True)
    truth.write_text("task = plan.select_next(data)\n", encoding="utf-8")

    aligned = tmp_path / "front-a" / "host" / "agent_loop_tick.py"
    aligned.parent.mkdir(parents=True)
    aligned.write_text(truth.read_text(encoding="utf-8"), encoding="utf-8")

    diverged_copy = tmp_path / "front-b" / "host" / "agent_loop_tick.py"
    diverged_copy.parent.mkdir(parents=True)
    diverged_copy.write_text(
        'task = plan.select_next(data, max_risk="confirm", profile=profile)\n',
        encoding="utf-8")

    absent = str(tmp_path / "front-c" / "host" / "agent_loop_tick.py")
    diverged, missing = _copy_alignment(
        str(truth), [str(aligned), str(diverged_copy), absent])
    assert diverged == [str(diverged_copy)]
    assert missing == [absent]


def test_vendored_tick_copies_are_byte_identical_to_the_hub_truth():
    """执行点副本必须与枢纽真源逐字节相同：改真源再 re-vendor，别在副本上就地改行为。"""
    ws_root = os.environ.get("WS_ROOT") or os.path.dirname(HUB)
    copies = [os.path.join(repo, "host", "agent_loop_tick.py")
              for repo in _registry_repos(ws_root)]
    # HC-31 的第四个执行点：老 INSP 链跑的是这份，不在任何战线仓里
    copies.append(os.path.join(
        os.path.expanduser("~"), ".openclaw", "scripts", "agent_loop_tick.py"))
    if not any(os.path.isfile(c) for c in copies):
        pytest.skip(f"WS_ROOT={ws_root} 下没有任何战线副本，裸克隆无从对账")
    diverged, _ = _copy_alignment(TICK, copies)
    assert not diverged, (
        "执行点副本与枢纽真源分叉（HC-37）——改 scripts/ 真源再 cp 到各战线 host/，"
        "在副本上就地改行为会让唯一那条自动派单通道静默死掉：\n  " + "\n  ".join(diverged))


# --- 台账回填：按标题查重不能把终态卡永远当成"在飞" ---------------------------
#
# 现网读数（2026-11-08，inspect 战线）：289 次 tick 只 created 3 张卡，其中 AG-15
# 一张就 skip_existing 了 24 次。根因不是闸太紧，是台账只进不出——tick 建卡时写
# backlog→planned，此后没有任何东西把它往前推，而 select_next 只认 backlog/planned，
# 于是这张卡永远是队首、按标题查重永远命中，整条自动派单通道就地死锁。
# 板面上 blocked=31 就是这么攒出来的：熔断的卡既不离开台账队列，也没人回填。


def _board_cards(front, *cards):
    with open(front["list_file"], "w", encoding="utf-8") as fh:
        json.dump([{"id": f"t_{i:08x}", "title": title, "status": status}
                   for i, (title, status) in enumerate(cards)], fh, ensure_ascii=False)


def _ledger_field(front, key):
    for line in open(front["backlog"], encoding="utf-8"):
        if line.startswith(f"    {key}: "):
            return line.split(":", 1)[1].strip()
    return ""


def _set_ledger_field(front, key, value):
    path = front["backlog"]
    text = open(path, encoding="utf-8").read()
    old = f"    {key}: {_ledger_field(front, key)}\n"
    assert old in text, f"台账里没有 {old!r} 这一行，改不动"
    open(path, "w", encoding="utf-8").write(text.replace(old, f"    {key}: {value}\n", 1))


ZZ_TITLE = "[ZZ-01][engineer] 给假战线派一张最小的 auto 卡以验证 tick 的看板一致性"


def test_terminal_board_card_reconciles_ledger_instead_of_shadowing_queue(front):
    """看板卡 done ⇒ 台账逐级走到 done，且绝不因此建第二张卡。"""
    _board_cards(front, (ZZ_TITLE, "done"))
    result = _run_tick(front, [])
    assert result.returncode == 0, result.stderr
    assert "RECONCILED task=ZZ-01 planned -> done" in result.stdout
    assert _ledger_field(front, "status") == "done"
    assert [r["action"] for r in _audit_rows(front)] == ["reconciled"]
    assert not os.path.exists(front["probe"] + ".wrapper"), "回填是记账，不该建卡"


def test_blocked_board_card_marks_ledger_blocked_with_reason(front):
    """看板卡熔断 ⇒ 台账 blocked。note 是 plan.set_status 强制的，缺了就抛。"""
    _board_cards(front, (ZZ_TITLE, "blocked"))
    result = _run_tick(front, [])
    assert result.returncode == 0, result.stderr
    assert _ledger_field(front, "status") == "blocked"
    row = _audit_rows(front)[0]
    assert (row["action"], row["board_status"], row["old"], row["new"]) == (
        "reconciled", "blocked", "planned", "blocked")


def test_reconcile_happens_before_the_inflight_gate(front):
    """板再忙也要让死卡让位。

    牙齿：回填若被挪到在飞闸之后，熔断卡就永远堵在队首——闸读不到新队首，
    队列死锁正是这条要防的。把顺序改掉，本用例立刻红。
    """
    _board_cards(front, (ZZ_TITLE, "done"))
    with open(front["running_file"], "w", encoding="utf-8") as fh:
        fh.write("fake-zy 1\n")
    result = _run_tick(front, [])
    assert result.returncode == 0, result.stderr
    assert "RECONCILED" in result.stdout
    assert "SKIP_GLOBAL_INFLIGHT" not in result.stdout
    assert _ledger_field(front, "status") == "done"


def test_dry_run_computes_the_reconcile_without_writing_the_ledger(front):
    """牙齿：dry-run 只许打印与写审计；回填台账和建卡一样，都是它不许碰的副作用。"""
    _board_cards(front, (ZZ_TITLE, "done"))
    result = _run_tick(front, ["--dry-run"])
    assert result.returncode == 0, result.stderr
    assert "DRY_RUN_RECONCILE task=ZZ-01 planned -> done" in result.stdout
    assert "未写台账" in result.stdout
    assert _ledger_field(front, "status") == "planned", "dry-run 动了台账"
    assert [r["action"] for r in _audit_rows(front)] == ["reconcile_dry_run"]
    assert not os.path.exists(front["probe"] + ".wrapper")


@pytest.mark.parametrize("risk", ["confirm", "human"])
def test_machine_never_reconciles_a_card_that_needs_human_signoff(front, risk):
    """牙齿：confirm/human 卡离开队列要人签字锚点，回填不许成为绕过签字的侧门。

    human 卡其实连 select_next 都进不来（max_risk="confirm"），一并钉住是为了
    以后谁放宽选卡档位时，这条边界不会跟着悄悄消失。
    """
    _set_ledger_field(front, "risk_level", risk)
    _board_cards(front, (ZZ_TITLE, "done"))
    result = _run_tick(front, [])
    assert result.returncode == 0, result.stderr
    assert "RECONCILED" not in result.stdout
    assert _ledger_field(front, "status") == "planned", f"{risk} 卡被机器收口了"


@pytest.mark.parametrize("ledger_status,board_status", [
    ("backlog", "done"),      # 人把它退回队列了，机器不代裁
    ("planned", "running"),   # 正在跑，不是终态
    ("planned", ""),          # CLI 没给 status，宁可不填也不猜
])
def test_only_a_planned_auto_card_at_board_terminal_state_is_reconciled(
        front, ledger_status, board_status):
    """牙齿：回填的准入面只有「台账 planned + auto + 看板终态」这一格。

    任一条放宽都会让机器去改人正在驱动的台账，或在状态未知时凭标题猜结局。
    """
    if ledger_status != "planned":
        _set_ledger_field(front, "status", ledger_status)
    _board_cards(front, (ZZ_TITLE, board_status))
    result = _run_tick(front, [])
    assert result.returncode == 0, result.stderr
    assert "RECONCILED" not in result.stdout
    assert _ledger_field(front, "status") == ledger_status
    assert [r["action"] for r in _audit_rows(front)] == ["skip_existing"]

