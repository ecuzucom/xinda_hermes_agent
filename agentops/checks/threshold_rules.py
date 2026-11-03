"""改动内容的红线检查（纯函数）：三条铁律里可以用文本判定的部分。

为什么放在 guard 而不是安全桥
    这些规则判的是**源码文本**（"有没有在 Python 侧另写一份限速"），不是运行时
    速度是否安全。运行时判定永远只在 `safety_validator.cpp` —— 这里多一条都不能
    变成第二套限速实现。

覆盖的三类历史缺陷
    * Python 侧复制限速数值（铁律 2 的反面教材）；
    * `/fire/module_hw` 被 `insp_fire_exec` 之外的代码调用（铁律 3）；
    * Agent 文档/技能树把阈值抄成第二份真源（doc/00 §2 单源裁定）。
"""
import re

SPEED_LITERAL = re.compile(
    r"\b(?:max_linear_speed|max_angular_speed|MAX_LINEAR_SPEED|MAX_ANGULAR_SPEED"
    r"|max_linear_accel|max_angular_accel)\b\s*[=:]\s*[-+]?\d")

MODULE_HW = "/fire/module_hw"
FIRE_OWNER_PREFIX = "src/insp_fire_exec/"


def speed_literals(text):
    """返回命中的限速字面量行（去重后最多 5 条，够定位即可）。"""
    hits = []
    for line in text.splitlines():
        if SPEED_LITERAL.search(line):
            hits.append(line.strip())
        if len(hits) >= 5:
            break
    return hits


def module_hw_violation(path, text):
    """喷放**调用方**只允许是 insp_fire_exec。

    硬件侧实现（`base_adapter.py` 的 `vendor_fire_hw` 钩子）与仿真/回归的模组
    桩（`run_fire_regression.py`）都是 `create_service` 提供方，出现在别处是正常
    的、必需的；真正的越权是“非 fire_exec 的代码去 **调用** 它”。所以只拦
    client/call 形态，不拦 service server。
    """
    if MODULE_HW not in text:
        return ""
    if path.startswith(FIRE_OWNER_PREFIX):
        return ""
    if "create_client" not in text and "call_async" not in text:
        return ""
    return f"{path} 调用了喷放出口 {MODULE_HW}，它只属于 insp_fire_exec 的六级联锁"


def scan_changed(changed_py, read_text):
    """对**本次改动**的 py 文件做检查；返回 [(path, rule, message)]。

    只扫改动文件: 全仓扫描会把历史注释也当成违规（例如 `safety_validator.cpp`
    的注释里合法地出现 `max_linear_speed`），那是误伤而不是安全。
    """
    problems = []
    for path in changed_py:
        try:
            text = read_text(path)
        except OSError:
            continue
        for line in speed_literals(text):
            problems.append((path, "speed-literal",
                             f"Python 侧不得复制限速数值: {line}"))
        message = module_hw_violation(path, text)
        if message:
            problems.append((path, "module-hw", message))
    return problems
