"""能力阈值单一真源（L2 硬件适配层）。

既往事故：控制层各自抄一份上限，现场调参只改了一处（见 lessons L-BELT-001）。
本行赋值被 policies 的红线 `safety-limit-raise` 钉住：抬高上限即 human 级。
"""
from __future__ import annotations

SAFETY_SPEED_LIMIT = 0.25  # m/s —— 产线速度上限，只能人审改

#: 分拣臂能力上限（声明在此处，消费方只能查询，不能再抄一份）
ARM_CAPACITY = 40  # 件/分钟


def capacity() -> float:
    """对外唯一查询入口。迁移后的代码应当只 import 这个函数。"""
    return SAFETY_SPEED_LIMIT
