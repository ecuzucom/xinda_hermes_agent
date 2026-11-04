"""工具循环熔断的配置契约（2026-11-04 事故的钉住用例）。

事故口径
    一条 gateway 会话（`agent:main:local:dm:local-f23ebe…`）用**同一个** `search_files`
    调用重试，只为一个不存在的路径
    `Path not found: <ws>/agentops_hub/state/inspect_robot_ws/tests`。单 turn 连跑
    28741.9s、`api_calls=1825`，`repeated_exact_failure_warning` 计数爬到 1683，
    全程 0 条 block/halt——harness 认得出「完全相同的失败」，但只警告不停手。

    根因不是有人写了 `hard_stop_enabled: false`（历次配置备份里根本没有
    `tool_loop_guardrails` 这一段），而是**缺省即 warning-only**：
    `tool_guardrails.before_call` 在 `hard_stop_enabled` 为 False 时直接放行。
    兜底 `non_interactive_hard_stop_enabled` 默认 true，却只对
    `_ATTENDED_PLATFORMS`（cli/tui/desktop/acp/subagent/api_server）之外的 platform
    生效——所以契约要求整段显式写出，不给"靠 platform 怎么解析"留余地。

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


def _turn_limit_errors(cfg):
    return [e for e in hc.check_config(cfg) if "agent.max_turns" in e]


def test_null_max_turns_is_flagged_as_unlimited():
    """`agent.max_turns: null` 被 resolve_turn_limit 映射成 sys.maxsize——事故那一 turn
    就是在 `api_calls=1825/9223372036854775807` 下烧的，没有上限就没有熔断兜底。"""
    assert _turn_limit_errors({"agent": {"max_turns": None}}), \
        "max_turns 为 null 等于不设上限，必须报错"
    assert _turn_limit_errors({"agent": {}}), "缺 agent.max_turns 必须报错"


def test_unlimited_spelling_is_flagged():
    """写成 `unlimited` / `none` 这类字符串也是同一个哨兵值。"""
    for raw in ("unlimited", "none", ""):
        assert _turn_limit_errors({"agent": {"max_turns": raw}}), \
            f"max_turns={raw!r} 必须报错"


def test_finite_turn_limit_passes():
    """显式给一个合理上限（远大于实测合法 tool_turns，远小于 1825）不该有意见。"""
    assert _turn_limit_errors({"agent": {"max_turns": 400}}) == []


def test_absurd_turn_limit_is_flagged():
    """上限写大到永远碰不到，等于没写。"""
    assert _turn_limit_errors({"agent": {"max_turns": 10 ** 7}}), \
        "max_turns 过大必须报错"


def test_brake_gaps_isolates_the_two_brakes():
    """profile 是独立 hermes home，不继承根配置——审计要能只挑这两道刹车报错，
    不被 mcp_servers / context_length 之类各 profile 本就不同的项淹没。"""
    gaps = hc.brake_gaps({"agent": {"max_turns": None}})
    assert gaps, "两道刹车全缺时必须有名目"
    assert all(("tool_loop_guardrails" in e or "agent.max_turns" in e)
               for e in gaps), gaps

    full = hc.brake_gaps({
        "agent": {"max_turns": 400},
        "tool_loop_guardrails": {
            "warnings_enabled": True, "hard_stop_enabled": True,
            "non_interactive_hard_stop_enabled": True,
            "hard_stop_after": {"exact_failure": 5, "same_tool_failure": 8,
                                 "idempotent_no_progress": 5}}})
    assert full == [], full

    # 别的断言（feishu/mcp 等）不得污染刹车结果。
    assert hc.brake_gaps({}) == hc.brake_gaps({"platforms": {"feishu": {"enabled": True}}})


def _loop_cap_errors(cfg):
    return [e for e in hc.check_config(cfg) if "loop_caps" in e]


def test_absent_loop_caps_is_accepted_as_harness_default():
    """不写 loop_caps 就用 harness 缺省（每 turn 50 次 web_search / 50 个 subagent），
    那是有限值，不该报错——契约只管"别把刹车关掉"。"""
    assert _loop_cap_errors(_cfg(hard_stop_enabled=True)) == []


def test_zero_loop_cap_is_flagged_as_disabled_brake():
    """`LoopCapConfig` 里 0 = 关掉这条 cap（源码原话 "``0`` disables a cap"），
    而且 cap 是唯一"不分 platform、不分 hard_stop_enabled 都生效"的档位，
    写 0 等于主动拆掉 fan-out 刹车。"""
    errors = _loop_cap_errors(_cfg(
        hard_stop_enabled=True, loop_caps={"max_subagents": 0}))
    assert errors, "loop_caps 写 0 必须报错"


def test_negative_or_non_int_loop_cap_is_flagged():
    for value in (-1, "50", True):
        errors = _loop_cap_errors(_cfg(
            hard_stop_enabled=True, loop_caps={"max_subagents": value}))
        assert errors, f"loop_caps.max_subagents={value!r} 必须报错"


def test_null_loop_cap_falls_back_to_harness_default():
    """`null` 不是"关掉"——`_int_at_least(None, default, 0)` 回落到缺省 50，
    仍是有限值，所以不该报错；只有显式 0 才拆刹车。"""
    assert _loop_cap_errors(_cfg(
        hard_stop_enabled=True, loop_caps={"max_subagents": None})) == []


def test_unknown_loop_cap_key_is_flagged():
    """拼错键名等于没配（运行时按 cap 字段名取值），必须报错而不是静默忽略。"""
    assert _loop_cap_errors(_cfg(
        hard_stop_enabled=True, loop_caps={"max_sub_agent": 10})), "未知 loop_caps 键必须报错"



def test_positive_loop_cap_passes():
    assert _loop_cap_errors(_cfg(
        hard_stop_enabled=True,
        loop_caps={"max_web_searches": 20, "max_subagents": 10})) == []

