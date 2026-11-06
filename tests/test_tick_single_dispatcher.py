"""单派发者守卫：同一战线只能有一条 tick 行（FC-11 的前置面）。

本机有两个 tick 安装器，各自只按自己的 marker 幂等：
  - scripts/install_front_tick_cron.sh                     → '# LEGION-TICK <slug>'（script 档）
  - <ws>/inspect_robot_ws/host/install_agent_loop_tick.sh  → '# INSP agent-loop-tick'（旧部署档）
互不知情时，同一 project-root 能装出两条 */30；两条共用由 --project-root 推出的同一把 flock，
于是每轮必有一条吃 LOCKED，而对方看不见它（--rollback 只 grep 自己的 marker）。

安装器会动真 crontab 并首跑派单，不能当夹具跑，所以这里做**静态**判据：
「按 project-root 拆行」与「装完回读断言恰好一条」两处守卫必须在场。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
FRONT = REPO / "scripts" / "install_front_tick_cron.sh"
LIVE = REPO / "agentops" / "checks" / "live_config.py"
# 战线根按 registry.legion.yaml 的口径取 <ws>（WS_ROOT，缺省同 scripts/legion_check.py），
# 不许把本机绝对工作根写进入库文件（隐私门 workspace-abs-path，教训 HC-27/B0-1 同族）。
WS_ROOT = Path(os.environ.get("WS_ROOT", "/tools/workspace"))
ROBOT_INSTALLER = WS_ROOT / "inspect_robot_ws" / "host" / "install_agent_loop_tick.sh"

# 只按自己 marker 拆行的旧写法：对面的那条会留下来，变成双派发者
NAIVE_STRIP = 'grep -v -F "$MARKER" "$CURRENT" > "$NEW"'
ROOT_COUNT = 'grep -cF -- "--project-root $PROJECT_ROOT"'


def strips_by_project_root(text: str) -> bool:
    """守卫在不在：拆的是「同一 root 的所有 tick 行」，而不是只拆自己那一条。"""
    return "--project-root" in text and "# INSP agent-loop-tick" in text


def test_front_installer_strips_legacy_tick_for_the_same_root():
    text = FRONT.read_text(encoding="utf-8")
    assert strips_by_project_root(text), (
        "install_front_tick_cron.sh 又退回只拆自己 marker 的写法了："
        "那条 '# INSP agent-loop-tick' 会留下来变成双派发者"
    )
    assert NAIVE_STRIP not in text, "旧的单 marker 拆行不得回退"


def test_front_installer_asserts_exactly_one_tick_line():
    text = FRONT.read_text(encoding="utf-8")
    assert ROOT_COUNT in text, "装完必须回读并数同一 root 的 tick 行数"
    assert "恰好 1 条" in text, "数出多行必须以非零退出收口，不能只打印"


@pytest.mark.skipif(not ROBOT_INSTALLER.exists(), reason="机器人战线不在本机（干净克隆口径）")
def test_robot_installer_defers_to_the_legion_tick_line():
    text = ROBOT_INSTALLER.read_text(encoding="utf-8")
    assert "# LEGION-TICK" in text, (
        "host/install_agent_loop_tick.sh 必须认得军团 script 档那一行并不再追加自己那条，"
        "否则两个安装器各自幂等 = 双 tick"
    )
    assert ROOT_COUNT in text, "该安装器也要自证单派发者"


def test_live_config_accepts_either_tick_marker():
    """漂移检测不许把「军团档接管」误报成缺标记，否则真正的双档信号会被噪音淹掉。"""
    text = LIVE.read_text(encoding="utf-8")
    assert '"# INSP agent-loop-tick" not in cron' in text
    assert '"# LEGION-TICK" not in cron' in text, (
        "live_config 的标记判据必须两 marker 任一在场即算认领"
    )


def test_the_two_markers_are_not_treated_as_one_dispatcher():
    """反证判据有牙：只有 marker、没有 root 拆行的文本必须过不了守卫。"""
    pre_fix = '# LEGION-TICK foo\n%s\n' % NAIVE_STRIP
    assert not strips_by_project_root(pre_fix), "永真式：判据必须能拒掉改动前的形态"
