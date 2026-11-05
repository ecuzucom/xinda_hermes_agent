"""执行运行时合同：九态、每回合统计、总 deadline。

看板与 CLI 共用这里的常量和数据结构，保证「一个 turn = 一个 task」的口径唯一：
- `TASK_STATUSES`/`TERMINAL_STATUSES` 是状态的单一真源；
- `TurnStats` 每回合独立计数，`snapshot()` 产出的 dict 同时供 `turn.finished`
  事件与 `run_turn()` 返回值使用，二者必须一致；
- `Deadline` 用可注入的单调假时钟，让重试退避与工具超时都能在真实预算内判定。
"""
from __future__ import annotations

import time

# 九个任务状态：前三个是非终态（活跃），后六个是终态（进成功率/失败率分母）。
TASK_STATUSES = (
    "queued", "running", "awaiting_human",
    "success", "failed", "interrupted", "timeout", "quota_limited", "denied",
)
TERMINAL_STATUSES = (
    "success", "failed", "interrupted", "timeout", "quota_limited", "denied",
)
# 未标记任务的默认画像。
DEFAULT_TASK_TYPE = "general"
DEFAULT_PROMPT_PROFILE = "default"


class TurnTimeout(Exception):
    """总任务 deadline 到期。"""


class TurnStats:
    """单个 turn 的独立计数；每回合新建实例，绝不跨回合累积。"""

    __slots__ = ("in_tok", "out_tok", "model_req", "model_fail",
                 "tool_calls", "tool_err", "human_wait_ms")

    def __init__(self):
        self.in_tok = 0
        self.out_tok = 0
        self.model_req = 0
        self.model_fail = 0
        self.tool_calls = 0
        self.tool_err = 0
        self.human_wait_ms = 0.0

    def snapshot(self, status, **fields):
        """返回只含当前 turn 计数的新 dict；显式 fields 覆盖默认值。"""
        snap = {
            "status": status,
            "in_tok": self.in_tok,
            "out_tok": self.out_tok,
            "model_req": self.model_req,
            "model_fail": self.model_fail,
            "tool_calls": self.tool_calls,
            "tool_err": self.tool_err,
            "human_wait_ms": round(self.human_wait_ms, 1),
            "error_type": None,
            "error": None,
        }
        snap.update(fields)
        return snap


class Deadline:
    """每回合总预算：默认 1800 秒，可注入假时钟做确定性的到期测试。"""

    __slots__ = ("timeout_s", "clock", "at")

    def __init__(self, timeout_s, clock=time.monotonic):
        timeout_s = float(timeout_s)
        if timeout_s <= 0:
            raise ValueError(f"task_timeout 必须为正数，收到 {timeout_s}")
        self.timeout_s = timeout_s
        self.clock = clock
        self.at = clock() + timeout_s

    def remaining_s(self):
        """剩余预算（不小于 0）。"""
        return max(0.0, self.at - self.clock())

    def expired(self):
        return self.clock() >= self.at

    def check(self):
        if self.expired():
            raise TurnTimeout(f"task deadline {self.timeout_s}s 已到期")
