"""分拣任务状态机（纯领域核）。

零 IO、零框架、零 hardware/control 依赖 —— 这条约束由
tests/static/test_layering.py 强制，不是靠本文件的注释。
不变量只能待在能脱离运行时单测的地方（docs/05 §1 纪律 3）。
"""
from __future__ import annotations

IDLE = "idle"
PRESENT = "present"
SCANNED = "scanned"
DESIGNATED = "designated"
DIVERTED = "diverted"

#: 合法跃迁表。加一条边就等于放开一个物理动作，改这张表属评审 + 人工确认范围。
TRANSITIONS = {
    IDLE: {PRESENT},
    PRESENT: {SCANNED, IDLE},
    SCANNED: {DESIGNATED, IDLE},
    DESIGNATED: {DIVERTED, IDLE},
    DIVERTED: {IDLE},
}

ALL_STATES = tuple(TRANSITIONS)


class IllegalTransition(RuntimeError):
    """非法状态跃迁。联锁的机器可读形态。"""


def assert_transition(current: str, nxt: str) -> str:
    """校验并返回目标状态；非法即抛 IllegalTransition。

    调用方**不许**在外部"顺手判一下"再放行（铁律 3）。
    """
    if current not in TRANSITIONS:
        raise IllegalTransition(f"未知当前状态: {current!r}")
    if nxt not in TRANSITIONS[current]:
        raise IllegalTransition(f"非法跃迁: {current} -> {nxt}")
    return nxt


def is_divertable(state: str) -> bool:
    """只有已指派（designated）的件才允许被 divert。

    characterization 用例会固化这条当前行为；搬动前后断言必须不变 ——
    那是"证明是重构而不是重写"的唯一可复算证据。
    """
    return DIVERTED in TRANSITIONS.get(state, set())
