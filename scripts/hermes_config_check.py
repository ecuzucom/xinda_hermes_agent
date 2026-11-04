#!/usr/bin/env python3
"""Hermes 配置契约检查: native schema + 64K 硬门槛 + 无 ROS 通路。

只读 YAML, 不启动 Hermes。--probe 额外请求 OpenAI 兼容 /models 端点。
退出码: 0 全过 / 1 有问题 / 2 用法或文件错误。
"""
import argparse
import ast
import glob
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

try:
    import yaml
except ImportError:
    sys.exit("需要 pyyaml: apt install python3-yaml")

# Hermes 0.22.4 hermes_cli/config_defaults.py 的顶层键 (pin 版本内有效)。
# 只用于挡住 V1.0 的 safety/audit 之类非 native 段; 新增 Hermes 版本时同步这里。
NATIVE_TOP_LEVEL = {
    "model", "providers", "fallback_providers", "fallback",
    "credential_pool_strategies", "toolsets", "database", "runtime",
    "max_concurrent_sessions", "max_live_sessions", "session", "attachments",
    "agent", "terminal", "web", "browser", "worktrees", "checkpoints",
    "context_file_max_chars", "context_file_read_timeout", "file_read_max_chars",
    "mcp_discovery_timeout", "mcp_single_query_discovery_timeout", "mcp",
    "mcp_servers", "platforms",
    "tool_output", "tool_loop_guardrails", "compression", "prompt_caching",
    "openrouter", "bedrock", "auxiliary", "display", "dashboard", "privacy",
    "tts", "stt", "voice", "vision", "wake_word", "human_delay", "context",
    "memory", "delegation", "prefill_messages_file", "goals", "loops", "moa",
    "skills", "curator", "honcho", "timezone", "slack", "discord", "whatsapp",
    "telegram", "mattermost", "matrix", "approvals", "command_allowlist",
    "quick_commands", "platform_hints", "plugins", "hooks", "hooks_auto_accept",
    "personalities", "auth", "security", "cron", "kanban", "bot_mode",
    "code_execution", "tools", "logging", "model_catalog", "model_overrides",
    "models_dev", "network", "monitoring", "gateway", "streaming", "sessions",
    "onboarding", "telemetry", "doctor", "updates", "lsp", "x_search", "vault",
    "secrets", "paste_collapse_threshold", "paste_collapse_threshold_fallback",
    "paste_collapse_char_threshold", "bot_desktop", "computer_use", "proxy",
    "desktop", "nous", "vertex", "local_runtime", "_config_version",
}

# V1.0 遗留键: 顶层 tools/mcp 在 Hermes 里确实存在, 但当时写的是不存在的子键。
LEGACY_SUBKEYS = {
    "tools": {"filesystem", "ros_log_reader", "patrol_log_path",
              "image_analysis", "image_path"},
    "mcp": {"port", "host", "allowed_callers"},
}

MIN_CONTEXT = 64_000

# 熔断阈值上限：超过这个数等于开了开关却没装刹车（见 tests/test_hermes_config_check.py）。
# 允许集取 harness 自己的缺省值（exact_failure 5 / same_tool_failure 8 / no_progress 5），
# 也就是 `ToolCallGuardrailConfig` 里那组字段默认值，不是另起一套。
HARD_STOP_CEILINGS = {"exact_failure": 5, "same_tool_failure": 8,
                      "idempotent_no_progress": 5}

# 单 turn 迭代上限的天花板。`agent.max_turns` 缺省/null 会被 resolve_turn_limit
# 映射成 sys.maxsize，2026-11-04 事故那一 turn 正是 `api_calls=1825/9223372036854775807`
# 连跑 28741.9s。400 的取法：实测合法 turn 的 tool_turns=53，留出约 7 倍余量，
# 同时把烧钱面压到事故量的 22% 以下。
MAX_TURN_LIMIT = 400

# loop_caps 支持的键（与运行时 _LOOP_CAPS 的 cap 字段名一致）。
LOOP_CAP_KEYS = ("max_web_searches", "max_subagents")

# profile 校验的允许集：从 MCP 节点 AST 解析 TOOLS 键（不 import rclpy）。
MCP_NODE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "src", "rosclaw", "mcp", "rosclaw_mcp_node.py")


def mcp_tool_names(path=MCP_NODE):
    """读 rosclaw_mcp_node.py 的 TOOLS 字典字面量键。"""
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "TOOLS":
                    return {k.value for k in node.value.keys
                            if isinstance(k, ast.Constant)}
    raise AssertionError(f"{path} 里找不到 TOOLS 字典字面量")


def check_profiles(directory, tools=None):
    """校验 host/hermes_profiles/*.yaml：include ⊆ TOOLS、不含运动越权/喷放。"""
    tools = set(tools or mcp_tool_names())
    errors = []
    if not os.path.isdir(directory):
        return [f"缺 profile 目录: {directory}"]
    seen = set()
    for name in sorted(os.listdir(directory)):
        if not name.endswith((".yaml", ".yml")):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, encoding="utf-8") as fh:
                data = yaml.safe_load(fh) or {}
        except (OSError, yaml.YAMLError) as exc:
            errors.append(f"{name}: 解析失败 {exc}")
            continue
        include = ((data.get("rosclaw") or {}).get("tools") or {}).get("include")
        if not isinstance(include, list) or not include:
            errors.append(f"{name}: 必须给 rosclaw.tools.include 非空列表")
            continue
        unknown = sorted(set(include) - tools)
        if unknown:
            errors.append(f"{name}: include 含未知工具 {unknown}（只能是 10 工具子集）")
        if any("module" in tool or "discharge" in tool for tool in include):
            errors.append(f"{name}: 喷放工具永远不在工具面内")
        if name.startswith("readonly") and set(include) & {
                "drive", "navigate_to_pose", "gimbal_rotate", "arm_task",
                "dog_set_pose", "emergency_stop"}:
            errors.append(f"{name}: readonly profile 不得包含运动/急停工具")
        if name.startswith("reviewer") and set(include) & {
                "drive", "navigate_to_pose", "gimbal_rotate", "arm_task",
                "dog_set_pose"}:
            errors.append(f"{name}: reviewer 只允许急停，不得包含运动工具")
        seen.add(name)
    if not seen:
        errors.append(f"{directory} 下没有任何 profile")
    return errors


def _loopback(url):
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return False
    return (parsed.scheme in ("http", "https")
            and parsed.hostname in ("127.0.0.1", "localhost", "::1"))


def check_config(cfg):
    errors = []

    def need(cond, msg):
        if not cond:
            errors.append(msg)

    need(isinstance(cfg, dict), "顶层必须是 map")
    if not isinstance(cfg, dict):
        return errors

    unknown = sorted(set(cfg) - NATIVE_TOP_LEVEL)
    need(not unknown, f"非 native 顶层键: {unknown}")

    for section, legacy in LEGACY_SUBKEYS.items():
        if section in cfg:
            value = cfg[section]
            need(isinstance(value, dict), f"{section} 必须是 map")
            if isinstance(value, dict):
                hit = sorted(set(value) & legacy)
                need(not hit, f"{section} 含 V1.0 遗留子键: {hit}")

    model = cfg.get("model")
    need(isinstance(model, dict), "model 必须是 map")
    if isinstance(model, dict):
        need(isinstance(model.get("default"), str) and model["default"],
             "model.default 必须是非空字符串")
        need(model.get("provider") == "custom",
             "model.provider 必须是 custom (本地 OpenAI 兼容端点)")
        base_url = model.get("base_url")
        need(isinstance(base_url, str) and _loopback(base_url),
             "model.base_url 必须是环回地址的 http(s) 端点")
        ctx = model.get("context_length")
        need(isinstance(ctx, int) and ctx >= MIN_CONTEXT,
             f"model.context_length 必须 >= {MIN_CONTEXT} (Hermes 0.22.4 硬门槛)")
        need("fallbacks" not in model,
             "model.fallbacks 不是 native 键; 用顶层 fallback_providers")

    memory = cfg.get("memory")
    need(isinstance(memory, dict) and memory.get("memory_enabled") is True,
         "memory.memory_enabled 必须显式为 true")

    servers = cfg.get("mcp_servers")
    need(isinstance(servers, dict), "mcp_servers 必须存在且为 map")
    if isinstance(servers, dict):
        # 只允许 rosclaw 一项（doc/00 §2 裁定）：多一个 server 就多一条没人审的
        # 通道；少一项或者把 command 改掉，则是“看起来能查运行时”的空架子。
        need(set(servers) == {"rosclaw"},
             "mcp_servers 只允许注册 rosclaw（10 个工具）；当前含 "
             f"{sorted(servers)}")
        entry = servers.get("rosclaw")
        need(isinstance(entry, dict), "rosclaw 必须是一个 map")
        if isinstance(entry, dict):
            need(entry.get("command") == "docker",
                 "rosclaw.command 必须是 docker（复用容器内 socket）")
            args = entry.get("args")
            need(isinstance(args, list) and "exec" in args and "-i" in args,
                 "rosclaw.args 必须含 exec/-i（stdio 契约：docker exec -i ...）")
            need(isinstance(args, list) and "rosclaw-mcp" in args,
                 "rosclaw.args 必须包含 rosclaw-mcp（否则连的不是安全桥 MCP）")
            tools = entry.get("tools")
            need(tools is None or isinstance(tools, dict),
                 "rosclaw.tools 必须是 map（include/exclude 白名单）")

    approvals = cfg.get("approvals")
    need(isinstance(approvals, dict), "approvals 必须是 map")
    if isinstance(approvals, dict):
        need(approvals.get("mode") in ("smart", "manual"),
             "approvals.mode 必须是 smart/manual (不能 off)")
        for key in ("cron_mode", "single_query_mode", "unattended_mode"):
            need(approvals.get(key) == "deny", f"approvals.{key} 必须是 deny")
        timeout = approvals.get("timeout")
        need(isinstance(timeout, int) and timeout > 0,
             "approvals.timeout 必须是正整数")
        if "deny" in approvals:
            deny = approvals["deny"]
            need(isinstance(deny, list) and all(isinstance(x, str) for x in deny),
                 "approvals.deny 必须是字符串列表")

    feishu = ((cfg.get("platforms") or {}).get("feishu")
              if isinstance(cfg.get("platforms"), dict) else None)
    need(isinstance(feishu, dict) and feishu.get("enabled") is False,
         "platforms.feishu.enabled 必须显式为 false (防止 gateway 崩溃循环)")

    # 工具循环熔断（2026-11-04 事故）：一条 local:dm 会话用同一个 search_files
    # （Path not found: <ws>/agentops_hub/state/inspect_robot_ws/tests）重试到
    # `repeated_exact_failure_warning` 计数爬到 1683，单 turn api_calls=1825 /
    # 28741.9s，全程 0 条 block/halt。事发时配置里根本没有 tool_loop_guardrails 段
    # （历次备份都没写过 hard_stop_enabled: false），于是走缺省 hard_stop_enabled=False，
    # 而 tool_guardrails.before_call 在该 flag 为 False 时直接放行——block/halt 档全废。
    # 兜底开关 non_interactive_hard_stop_enabled 只对 _ATTENDED_PLATFORMS
    # {cli,tui,desktop,acp,subagent,api_server} 之外的 platform 生效，不能把安全性
    # 寄托在 platform 怎么解析上；段必须显式给出、hard_stop 必须显式为 true。
    loop = cfg.get("tool_loop_guardrails")
    need(isinstance(loop, dict),
         "tool_loop_guardrails 必须显式给出（缺省 warning-only，同参数死循环不会停）")
    if isinstance(loop, dict):
        need(loop.get("hard_stop_enabled") is True,
             "tool_loop_guardrails.hard_stop_enabled 必须为 true")
        need(loop.get("non_interactive_hard_stop_enabled") is True,
             "tool_loop_guardrails.non_interactive_hard_stop_enabled 必须为 true")
        after = loop.get("hard_stop_after")
        need(isinstance(after, dict),
             "tool_loop_guardrails.hard_stop_after 必须是 map")
        if isinstance(after, dict):
            for key, ceiling in HARD_STOP_CEILINGS.items():
                value = after.get(key)
                need(isinstance(value, int) and 0 < value <= ceiling,
                     f"tool_loop_guardrails.hard_stop_after.{key} 必须是 1~{ceiling} 的整数"
                     f"（当前 {value!r}；超出等于没装刹车）")
        # loop_caps 是唯一"不分 platform、不分 hard_stop_enabled 都生效"的档位；
        # LoopCapConfig 里 0 = 关掉这条 cap，所以只禁 0/非整数，不规定具体大小
        # （不写就用 harness 缺省 50/50，那本身是有限值）。
        caps = loop.get("loop_caps")
        if caps is not None:
            need(isinstance(caps, dict),
                 "tool_loop_guardrails.loop_caps 必须是 map")
            if isinstance(caps, dict):
                unknown = sorted(set(caps) - set(LOOP_CAP_KEYS))
                need(not unknown,
                     f"tool_loop_guardrails.loop_caps 不认的键: {unknown}"
                     f"（只支持 {sorted(LOOP_CAP_KEYS)}）")
                for key in LOOP_CAP_KEYS:
                    value = caps.get(key)
                    if value is None:
                        continue
                    need(isinstance(value, int) and not isinstance(value, bool)
                         and value > 0,
                         f"tool_loop_guardrails.loop_caps.{key} 必须是正整数"
                         f"（当前 {value!r}；0 会关掉这条 cap，fan-out 就没有上限了）")

    # 单 turn 迭代上限：熔断阈值管「重复同样的失败」，上限管「一直不重复但一直不停」，
    # 两者不可互相替代——只修 tool_loop_guardrails 不足以给这一 turn 收口。
    agent = cfg.get("agent")
    turns = agent.get("max_turns") if isinstance(agent, dict) else None
    need(isinstance(turns, int) and not isinstance(turns, bool)
         and 0 < turns <= MAX_TURN_LIMIT,
         f"agent.max_turns 必须是 1~{MAX_TURN_LIMIT} 的整数（当前 {turns!r}；"
         "null/unlimited 会被 resolve_turn_limit 映射成 sys.maxsize = 单 turn 无上限）")

    return errors


def brake_gaps(cfg):
    """只看两道刹车（熔断 + 单 turn 上限），别的断言不参与。

    profile 是独立 hermes home：gateway 的 routed profile 各自读自己的 config.yaml，
    不继承根配置（`agent.max_turns` 走 `_current_max_iterations` 的 override 分支，
    guardrails 走 `_load_agent_config()`）。所以根配置装了刹车不等于全线装了。
    """
    return [e for e in check_config(cfg)
            if "tool_loop_guardrails" in e or "agent.max_turns" in e]


def iter_homes(home):
    """根配置 + 各 profile home 的 config.yaml（含 archived，served 列表里仍有它们）。"""
    for rel in sorted(glob.glob(os.path.join(home, "config.yaml"))
                      + glob.glob(os.path.join(home, "profiles", "*", "config.yaml"))
                      + glob.glob(os.path.join(home, "profiles-archived", "*", "config.yaml"))):
        yield rel


def audit_homes(home):
    """返回 [(路径, 刹车缺口)]；读不到的文件记为一条缺口而不是异常。"""
    report = []
    for path in iter_homes(home):
        try:
            with open(path, encoding="utf-8") as fh:
                cfg = yaml.safe_load(fh) or {}
        except (OSError, yaml.YAMLError) as exc:
            report.append((path, [f"读不到配置: {exc}"]))
            continue
        report.append((path, brake_gaps(cfg) if isinstance(cfg, dict) else ["配置不是 map"]))
    return report


def probe(cfg):
    model = cfg.get("model") or {}
    base_url = str(model.get("base_url") or "").rstrip("/")
    model_id = model.get("default")
    if not base_url or not model_id:
        return ["probe: 缺 model.base_url 或 model.default"]
    url = base_url + "/models"
    req = urllib.request.Request(url)
    if (api_key := model.get("api_key")):
        req.add_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.load(resp)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return [f"probe: {url} 不可用: {exc}"]
    ids = [m.get("id") for m in payload.get("data", [])
           if isinstance(m, dict)]
    if model_id not in ids:
        return [f"probe: {model_id!r} 不在 {url} 的模型列表 {ids}"]
    return []


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("path", nargs="?",
                    default=os.path.join(
                        os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")),
                        "config.yaml"))
    ap.add_argument("--probe", action="store_true",
                    help="请求 model.base_url + /models 验证模型已加载")
    ap.add_argument("--profiles", action="store_true",
                    help="只校验 host/hermes_profiles/*.yaml 的工具面 ACL")
    ap.add_argument("--profile-dir", default=os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "host", "hermes_profiles"))
    ap.add_argument("--all-homes", nargs="?", default=None, const=os.path.join(
        os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))),
        metavar="HOME",
        help="只审计两道刹车，覆盖 HOME 下根配置与所有 profile home（只读，不改写）")
    args = ap.parse_args()

    if args.all_homes:
        report = audit_homes(args.all_homes)
        bad = [(p, gaps) for p, gaps in report if gaps]
        for path, gaps in bad:
            for gap in gaps:
                print(f"FAIL {os.path.relpath(path, args.all_homes)}: {gap}")
        if bad:
            print(f"HERMES_BRAKES_FAILED files={len(bad)}/{len(report)}")
            return 1
        print(f"HERMES_BRAKES_OK files={len(report)}")
        return 0

    if args.profiles:
        errors = check_profiles(args.profile_dir)
        if errors:
            for err in errors:
                print(f"FAIL {err}")
            return 1
        names = sorted(n for n in os.listdir(args.profile_dir)
                       if n.endswith((".yaml", ".yml")))
        print(f"HERMES_PROFILES_OK n={len(names)} tools={len(mcp_tool_names())}")
        return 0

    if not os.path.isfile(args.path):
        print(f"FAIL 找不到配置: {args.path}", file=sys.stderr)
        return 2
    try:
        with open(args.path, encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)
    except (OSError, yaml.YAMLError) as exc:
        print(f"FAIL 解析配置失败: {exc}", file=sys.stderr)
        return 2

    errors = check_config(cfg)
    if not errors and args.probe:
        errors += probe(cfg)

    if errors:
        for err in errors:
            print(f"FAIL {err}")
        return 1
    print(f"HERMES_CONFIG_OK {args.path}")
    if args.probe:
        print(f"HERMES_PROBE_OK {(cfg.get('model') or {}).get('default')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
