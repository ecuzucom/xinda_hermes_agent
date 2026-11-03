"""规划层（L3）。

现状：本文件仍直读 `belt.hardware.limits` 的常量入口，登记在分层白名单里，
由 T-BELT-MOVE-001 迁移（白名单只减不增）。
"""
from __future__ import annotations

from belt.domain import sort_state
from belt.hardware.limits import capacity


def plan_speed(target_mps: float) -> float:
    """目标速度不得越过能力上限（上限只有一个真源：hardware/limits.py）。"""
    return min(target_mps, capacity())


def next_state(current: str, event: str) -> str:
    """状态推进的唯一入口：不合法就直接抛，不在这里兜圈子。"""
    mapping = {
        "item_seen": sort_state.PRESENT,
        "scanned": sort_state.SCANNED,
        "designated": sort_state.DESIGNATED,
        "divert": sort_state.DIVERTED,
        "reset": sort_state.IDLE,
    }
    if event not in mapping:
        raise sort_state.IllegalTransition(f"未知事件: {event!r}")
    return sort_state.assert_transition(current, mapping[event])
