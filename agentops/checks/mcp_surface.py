"""MCP 能力面契约（纯函数）：只允许一条 ROS 执行面。

为什么要有它
    `doc/00 §2` 与 `team.yaml.hard_boundaries` 都写明"Agent 的 ROS 能力只有
    rosclaw 那 10 个工具"，但 `config/openclaw.json.example` 里确实还有
    `infer_switch`（主机侧模型分时切换，非 ROS）。规则如果只写在文档里，第三个
    server 就能静默加进来 —— 所以把判定抽成纯函数，静态用例与 guard 共用一份。

判定口径
    * ROS 类 server：配置里出现 `RMW_IMPLEMENTATION` / `rosclaw-mcp` /
      `ROS_DOMAIN_ID`，或显式 `ros: true`。
    * ROS 类 server 只允许叫 `rosclaw`。
    * 非 ROS server 必须显式 `ros: false` 且写 `purpose`（否则下一个人无法判断
      它是不是偷偷开了第二条执行面）。
    * Hermes 配置的 `mcp_servers` 必须恰好是 `{rosclaw}`；收窄只允许用
      `rosclaw.tools.include`，且 include 必须是 10 个工具的子集。

边界
    只读文本/JSON/YAML，不启动任何进程，不连 socket。
"""
import json
import os

MCP_TOOLS = (
    "robot_status", "fire_status", "safety_check", "drive",
    "navigate_to_pose", "gimbal_rotate", "camera_capture",
    "dog_set_pose", "arm_task", "emergency_stop",
)

#: OpenClaw 把 MCP 工具暴露成 `<server-prefix>__<tool>`（2026-10-28 用
#: `openclaw mcp probe rosclaw --json` 实测：10 个 `rosclaw__<tool>`）。
#: 写错前缀不会报错，只会让白名单**什么都匹配不到** —— 所以用例里必须对真实名。
OPENCLAW_MCP_PREFIX = "rosclaw__"

#: Agent 级白名单里允许出现的非 ROS 工具（巡检/派单最小集）。
#: `exec` 用于跑白名单脚本（已收 ask），`read` 用于看配置与报告。
OPENCLAW_AGENT_CORE_TOOLS = ("exec", "read")

#: 永远不该给业务 agent 的宽面（不是“没用到”，而是“不该有”）。
OPENCLAW_AGENT_FORBIDDEN_TOOLS = (
    "browser", "message", "write", "edit", "apply_patch", "cron",
    "sessions_spawn", "subagents", "group:fs", "group:runtime",
    "group:plugins", "group:messaging", "group:ui",
)

_ROS_HINTS = ("rosclaw", "RMW_IMPLEMENTATION", "ROS_DOMAIN_ID", "rmw_cyclonedds")


def _load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _load_yaml(path):
    import yaml
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def is_ros_server(name, cfg):
    """判断一个 MCP server 是否属于 ROS 执行面（保守：命中任一 hint 即算）。"""
    if not isinstance(cfg, dict):
        return False
    if cfg.get("ros") is True:
        return True
    blob = json.dumps({"name": name, **cfg}, ensure_ascii=False)
    return any(hint in blob for hint in _ROS_HINTS)


def check_openclaw(path):
    """校验 OpenClaw 模板的 MCP 面；返回问题列表（空 = 合规）。"""
    if not os.path.exists(path):
        return [f"缺少 OpenClaw 模板: {path}"]
    try:
        data = _load_json(path)
    except ValueError as exc:
        return [f"OpenClaw 模板不是合法 JSON: {exc}"]
    servers = ((data.get("mcp") or {}).get("servers") or {})
    if not isinstance(servers, dict):
        return ["mcp.servers 必须是对象"]
    problems = []
    if "rosclaw" not in servers:
        problems.append("缺少必需的 rosclaw server")
    for name, cfg in servers.items():
        if is_ros_server(name, cfg) and name != "rosclaw":
            problems.append(
                f"ROS 执行面只允许 rosclaw，发现第二个: {name}"
                "（需要新能力时扩展 rosclaw 工具，不新增 server）")
        if not is_ros_server(name, cfg):
            if cfg.get("ros") is not False:
                problems.append(f"{name}: 非 ROS server 必须显式声明 \"ros\": false")
            if not cfg.get("purpose"):
                problems.append(f"{name}: 非 ROS server 必须写 purpose（为什么不是执行面）")
    return problems


def check_hermes(path):
    """校验 Hermes 配置：mcp_servers 恰好 rosclaw，tools.include 只能是 10 工具子集。"""
    if not os.path.exists(path):
        return [f"缺少 Hermes 配置: {path}"]
    try:
        data = _load_yaml(path)
    except Exception as exc:  # noqa: BLE001 - 解析失败也要给出可读原因
        return [f"Hermes 配置解析失败: {exc}"]
    servers = data.get("mcp_servers") or {}
    if not isinstance(servers, dict):
        return ["mcp_servers 必须是对象"]
    keys = set(servers)
    problems = []
    if keys != {"rosclaw"}:
        problems.append(
            f"mcp_servers 必须恰好是 {{rosclaw}}，实得 {sorted(keys)}")
    rosclaw = servers.get("rosclaw") or {}
    if isinstance(rosclaw, dict):
        include = ((rosclaw.get("tools") or {}).get("include"))
        if include is not None:
            unknown = sorted(set(include) - set(MCP_TOOLS))
            if unknown:
                problems.append(f"tools.include 含未知工具: {unknown}")
    return problems


def check_profiles(directory, tools=MCP_TOOLS):
    """校验 host/hermes_profiles/*.yaml：include 必须是 10 工具子集，且不得含喷放。"""
    problems = []
    if not os.path.isdir(directory):
        return [f"缺少 profile 目录: {directory}"]
    for name in sorted(os.listdir(directory)):
        if not name.endswith((".yaml", ".yml")):
            continue
        path = os.path.join(directory, name)
        data = _load_yaml(path)
        include = (data.get("rosclaw") or {}).get("tools", {}).get("include")
        if not isinstance(include, list) or not include:
            problems.append(f"{name}: 必须给 rosclaw.tools.include 非空列表")
            continue
        unknown = sorted(set(include) - set(tools))
        if unknown:
            problems.append(f"{name}: include 含未知/越权工具 {unknown}")
        if any("fire" in tool and "module" in tool for tool in include):
            problems.append(f"{name}: 喷放工具永远不在工具面内")
    return problems


def check_openclaw_agent_tools(path, tools=MCP_TOOLS):
    """校验 OpenClaw 的 agent 级工具白名单（`agents.entries.*.tools.allow`）。

    为什么需要这一层
        `tools.allow` 一旦设置就是**白名单**（deny wins，未列出的全部不可用）。
        名字写错不会报错，只会让该 agent 静默失去对应能力 —— 现场表现为
        “明明配了却调不动”，极难归因。所以把三个能静态判定的事前钉住：
        工具 id 得是真名、必需项得在、宽面不得在。
    """
    problems = []
    try:
        cfg = _load_json(path)
    except (OSError, ValueError) as exc:
        return [f"无法读取 {path}: {exc}"]
    entries = ((cfg.get("agents") or {}).get("entries") or {})
    if not isinstance(entries, dict):
        return ["agents.entries 必须是对象"]
    for name, entry in sorted(entries.items()):
        policy = ((entry or {}).get("tools") or {})
        allow, also = policy.get("allow"), policy.get("alsoAllow")
        if allow and also:
            # OpenClaw 配置校验会直接拒掉这个组合，别等到现场才发现
            problems.append(f"{name}: allow 与 alsoAllow 不得同时设置")
        if allow is None:
            continue
        if not isinstance(allow, list) or not allow:
            problems.append(f"{name}: tools.allow 必须是非空列表（空 = 全部禁用）")
            continue
        for item in allow:
            item = str(item)
            if item.startswith(OPENCLAW_MCP_PREFIX):
                tool = item[len(OPENCLAW_MCP_PREFIX):]
                if tool not in tools:
                    problems.append(
                        f"{name}: {item} 不是 rosclaw 的真实工具（前缀实测为 "
                        f"'{OPENCLAW_MCP_PREFIX}'，工具 ∈ {list(tools)}）")
                continue
            if "__" in item and not item.startswith(OPENCLAW_MCP_PREFIX):
                # 常见错法：照 Claude Code 那边的 `mcp__<server>__<tool>` 写
                problems.append(
                    f"{name}: {item} 前缀不对（OpenClaw 暴露的是 "
                    f"'{OPENCLAW_MCP_PREFIX}<tool>'，写错就一条也匹配不到）")
                continue
            if item not in OPENCLAW_AGENT_CORE_TOOLS:
                problems.append(
                    f"{name}: {item} 不在受控核心工具集 "
                    f"{list(OPENCLAW_AGENT_CORE_TOOLS)} 内（新增前先问安全边界）")
        for bad in OPENCLAW_AGENT_FORBIDDEN_TOOLS:
            if bad in allow:
                problems.append(f"{name}: 业务 agent 不得拥有宽面工具 {bad}")
        if "exec" not in allow:
            # 派单技能靠 exec 跑白名单脚本；没有它 dispatch 直接不可用
            problems.append(f"{name}: 白名单缺 exec（派单/巡检脚本跑不了）")
        missing = sorted(set(tools) - {str(x)[len(OPENCLAW_MCP_PREFIX):]
                                      for x in allow
                                      if str(x).startswith(OPENCLAW_MCP_PREFIX)})
        if missing:
            problems.append(f"{name}: 白名单漏了 rosclaw 工具 {missing}（会静默失去能力）")
    return problems
