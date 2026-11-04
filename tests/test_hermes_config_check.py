"""工具循环熔断的配置契约（2026-11-04 事故的钉住用例）。

事故口径
    一条 gateway 会话（`agent:main:local:dm:local-f23ebe…`）用**同一个** `search_files`
    调用重试 1590 次、单 turn 连跑 448 分钟，只为一个不存在的路径
    `Path not found: /tools/workspace/agentops_hub/state/inspect_robot_ws/tests`。
    harness 每次都识别出「完全相同的失败」并发 `repeated_exact_failure_warning`，
    但默认值 `tool_loop_guardrails.hard_stop_enabled: false` 让它只警告不熔断。

边界
    只喂 dict 给 `check_config`，不读本机 `~/.hermes/config.yaml`，也不发网络请求。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "scripts"))

import hermes_config_check as hc  # noqa: E402


def _guardrail_errors(cfg):
    return [e for e in hc.check_config(cfg) if "tool_loop_guardrails" in e]


def _cfg(**guardrails):
    return {"tool_loop_guardrails": dict(guardrails)}


def test_absent_guardrail_section_is_flagged():
    """没写这一段就等于 warning-only——本机这次就是这么烧了 7 小时。"""
    assert _guardrail_errors({}), "缺 tool_loop_guardrails 必须报错"


def test_warning_only_config_is_flagged():
    """`warnings_enabled: true` 不算熔断，别让它蒙混过关。"""
    errors = _guardrail_errors(_cfg(warnings_enabled=True,
                                    hard_stop_enabled=False))
    assert errors, "hard_stop_enabled=false 必须报错"


def test_hard_stop_enabled_with_sane_threshold_passes():
    """开关打开、阈值合理（第 5 次掐）时不该有意见。"""
    errors = _guardrail_errors(_cfg(
        warnings_enabled=True, hard_stop_enabled=True,
        non_interactive_hard_stop_enabled=True,
        hard_stop_after={"exact_failure": 5, "same_tool_failure": 8,
                         "idempotent_no_progress": 5}))
    assert errors == [], errors


def test_ridiculously_high_threshold_is_flagged():
    """阈值写大到永远碰不到，等于开了开关却没装刹车。"""
    errors = _guardrail_errors(_cfg(
        hard_stop_enabled=True,
        hard_stop_after={"exact_failure": 1000}))
    assert errors, "exact_failure 阈值过大必须报错"
