"""纯核单测：不变量 + characterization 断言。

运行：python3 -m pytest tests/unit/test_sort_state.py -q
这里**不需要** ROS/设备/网络——纯核的意义就是能被这样跑。
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..", "..", "src")))

from belt.control import planner  # noqa: E402
from belt.domain import sort_state  # noqa: E402

LEGAL = [
    (sort_state.IDLE, "item_seen", sort_state.PRESENT),
    (sort_state.PRESENT, "scanned", sort_state.SCANNED),
    (sort_state.SCANNED, "designated", sort_state.DESIGNATED),
    (sort_state.DESIGNATED, "divert", sort_state.DIVERTED),
    (sort_state.DIVERTED, "reset", sort_state.IDLE),
]

# 非法跃迁：未经 designated 不许 divert（联锁的机器可读形态，lessons L-BELT-002）
ILLEGAL = [
    (sort_state.IDLE, "divert"),
    (sort_state.PRESENT, "divert"),
    (sort_state.SCANNED, "divert"),
    (sort_state.IDLE, "scanned"),
    (sort_state.DIVERTED, "divert"),
]


@pytest.mark.parametrize("current,event,expected", LEGAL)
def test_legal_chain(current, event, expected):
    assert planner.next_state(current, event) == expected


@pytest.mark.parametrize("current,event", ILLEGAL)
def test_illegal_divert_is_refused(current, event):
    with pytest.raises(sort_state.IllegalTransition):
        planner.next_state(current, event)


def test_unknown_event_raises():
    with pytest.raises(sort_state.IllegalTransition):
        planner.next_state(sort_state.IDLE, "teleport")


# ── characterization：固化"当前行为"，搬动前后断言不变，用来证明是重构不是重写 ──
def test_characterization_speed_is_capped():
    assert planner.plan_speed(10.0) <= 0.25      # 上限来自 hardware/limits.py
    assert planner.plan_speed(0.1) == 0.1


def test_characterization_divertable_only_from_designated():
    assert sort_state.is_divertable(sort_state.DESIGNATED) is True
    assert sort_state.is_divertable(sort_state.SCANNED) is False
