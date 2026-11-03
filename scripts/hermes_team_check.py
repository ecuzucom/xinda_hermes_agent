#!/usr/bin/env python3
"""多智能体项目团队启动文件校验（只读，可在无 ROS 宿主上跑）。

校验对象
    config/agents/team.yaml      角色 / 工具面 / 交接 / 人工审批 / 技能清单
    config/agents/prompts/*.md   五份角色提示词
    config/agents/kickoff.md     第一条消息与最小闭环
    config/agents/task_library.yaml    五个 ROS 域的任务卡与执行边界
    config/agents/safety_policy.yaml   三级执行 / 审批矩阵 / 沙箱层 / 事故停机
    config/agents/release_flow.md      发布门禁、证据、签核与回滚
    config/agents/recovery_checklist.md 故障处置与恢复后验证
    host/hermes_config.host.yaml Hermes 仍只注册 rosclaw、64K 后端不变
    config/openclaw.json.example 飞书仍显式关闭

为什么要有这一层
    角色文件最容易出现的漂移不是错别字，而是**权限漂移**：某个角色多了一个运动
    工具、某个技能引用了不存在的 make 目标、Hermes 被加了第二个 MCP server。
    这些改动在 Markdown 里看起来都"很合理"，但会让"评审者能移动机器人"或
    "Agent 拿到喷放入口"这类结论悄悄成立。所以把边界写成机器断言，而不是靠人读。

边界
    * 只读：不启动 Hermes / ROS / 容器，不改文件，不联网；
    * 不复制安全阈值：阈值仍只来自 src/rosclaw/config/safety_config.yaml；
    * 工具名用 ast 解析 rosclaw_mcp_node.py 的 TOOLS 字面量（不 import，避免要 ROS）。

退出码
    0 = TEAM_CHECK_OK ; 1 = 校验失败（逐条列出）; 2 = 用法或文件错误。
"""
import argparse
import ast
import json
import os
import re
import sys

try:
    import yaml
except ImportError:
    sys.exit("需要 pyyaml: apt install python3-yaml")

WS = os.environ.get(
    "INSPECT_WS",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

TEAM = os.path.join(WS, "config", "agents", "team.yaml")
KICKOFF = os.path.join(WS, "config", "agents", "kickoff.md")
PROMPT_DIR = os.path.join(WS, "config", "agents", "prompts")
HERMES_CFG = os.path.join(WS, "host", "hermes_config.host.yaml")
OPENCLAW = os.path.join(WS, "config", "openclaw.json.example")
MCP_NODE = os.path.join(WS, "src", "rosclaw", "mcp", "rosclaw_mcp_node.py")
SKILL_TREE = os.path.join(WS, "config", "openclaw_skill_tree.yaml")
MAKEFILE = os.path.join(WS, "Makefile")
TASK_LIB = os.path.join(WS, "config", "agents", "task_library.yaml")
SAFETY_POLICY = os.path.join(WS, "config", "agents", "safety_policy.yaml")
RELEASE_FLOW = os.path.join(WS, "config", "agents", "release_flow.md")
RECOVERY = os.path.join(WS, "config", "agents", "recovery_checklist.md")
EVOLUTION_POLICY = os.path.join(WS, "config", "agents", "evolution_policy.yaml")
EVOLUTION_PLAYBOOK = os.path.join(WS, "config", "agents", "evolution_playbook.md")
EVOLVE_CLI = os.path.join(WS, "host", "hermes_evolve.py")
PROFILES_DIR = os.path.join(WS, "host", "hermes_profiles")

REQUIRED_ROLES = {"coordinator", "architect", "engineer", "reviewer", "documenter"}
MOTION_TOOLS = {"drive", "navigate_to_pose", "gimbal_rotate", "dog_set_pose", "arm_task"}
REVIEWER_TOOLS = {"safety_check", "robot_status", "fire_status", "emergency_stop"}
FORBIDDEN_TOOL_NAMES = {"fire_trigger", "fire_module_hw", "module_hw", "fire_module"}
MOTION_VALUES = {"denied", "emergency_stop_only", "approval_required_outside_sim"}
REQUIRED_APPROVALS = {
    "hardware_motion_outside_sim", "safety_threshold_change",
    "motion_chain_restart", "remote_deploy", "discharge_media_change",
    "release_signoff",
}
SKILL_MODES = {"dev", "sim", "real"}
REQUIRED_DOMAINS = {"chassis", "slam", "gimbal_arm", "patrol_nav", "vla_fire"}
RISK_LEVELS = {"low", "medium", "high", "critical"}
EXECUTION_LEVELS = {"auto", "confirm", "human"}
TASK_ENTRY_KEYS = {"mcp", "make", "scripts", "read"}
REQUIRED_POLICY_FORBIDDEN = {
    "fire_trigger", "fire_module_hw", "raw_ros_cli", "direct_cmd_vel",
    "safety_threshold_edit", "gate_weakening", "blind_motion_chain_restart",
}
# 安全策略文件不得复制阈值键；数值唯一真源是 safety_config.yaml。
THRESHOLD_KEY = re.compile(
    r"\b(max_(?:linear|angular)_speed|battery_critical|critical_threshold|"
    r"confirm_ttl|max_c\b|max_deg|timeout_sec|min_distance|ttl_sec)\b")
RUNTIME_PREFIXES = ("data/logs/", "data/maps/", "data/images/", "data/bags/",
                    "data/datasets/", "data/reports/", "install/", "build/",
                    "log/")
RISKY_PATTERNS = (
    ("ros2 topic pub", re.compile(r"ros2\s+topic\s+pub")),
    ("ros2 service call", re.compile(r"ros2\s+service\s+call")),
    ("ros2 action send_goal", re.compile(r"ros2\s+action\s+send_goal")),
    ("shell=True", re.compile(r"shell\s*=\s*True")),
    ("--no-verify", re.compile(r"--no-verify")),
    ("git reset --hard", re.compile(r"git\s+reset\s+--hard")),
    ("pkill -f", re.compile(r"pkill\s+-f")),
)


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _load_yaml(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _tools_in_mcp_node():
    """ast 解析 TOOLS 字典字面量 -> {工具名: 描述}，不 import rclpy。"""
    tree = ast.parse(_read(MCP_NODE))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "TOOLS":
                    return {k.value: v.value for k, v in zip(
                        node.value.keys, node.value.values)
                        if isinstance(k, ast.Constant)}
    raise AssertionError("rosclaw_mcp_node.py 里找不到 TOOLS 字典字面量")


def _make_targets():
    return set(re.findall(r"^([A-Za-z][A-Za-z0-9_-]*):",
                          _read(MAKEFILE), re.MULTILINE))


def _openclaw_skill_ids():
    cfg = _load_yaml(SKILL_TREE)
    return {s.get("skill_id") for s in (cfg.get("skills") or [])
            if isinstance(s, dict) and s.get("skill_id")}


def _path_ok(ref):
    if not isinstance(ref, str) or not ref:
        return False
    if ref.startswith(RUNTIME_PREFIXES):
        return True
    return os.path.exists(os.path.join(WS, ref))


def _check_prompt(role, tools, errors):
    path = os.path.join(WS, role.get("prompt", ""))
    if not role.get("prompt") or not os.path.isfile(path):
        errors.append(f"{role.get('id')}: 提示词不存在 {role.get('prompt')!r}")
        return
    if not os.path.abspath(path).startswith(os.path.abspath(PROMPT_DIR) + os.sep):
        errors.append(f"{role.get('id')}: 提示词必须放在 config/agents/prompts/ 下")
    text = _read(path)
    for anchor in ("AGENTS.md", "doc/09", "证据"):
        if anchor not in text:
            errors.append(f"{role.get('id')}: 提示词缺少锚点 {anchor!r}")
    if "停下" not in text and "人工" not in text:
        errors.append(f"{role.get('id')}: 提示词没有“停下/人工批准”类拒绝条件")
    for tool in role.get("mcp_tools") or []:
        if tool not in text:
            errors.append(f"{role.get('id')}: 提示词没有写明工具 {tool!r}")
    for label, pattern in RISKY_PATTERNS:
        if pattern.search(text):
            errors.append(f"{role.get('id')}: 提示词出现危险写法 {label!r}")


def _check_roles(cfg, tools, errors):
    roles = cfg.get("roles")
    if not isinstance(roles, list):
        errors.append("roles 必须是列表")
        return {}, {}
    by_id = {}
    for role in roles:
        if not isinstance(role, dict) or not role.get("id"):
            errors.append(f"角色条目缺 id: {role!r}")
            continue
        rid = role["id"]
        if rid in by_id:
            errors.append(f"角色 id 重复: {rid}")
        by_id[rid] = role

    if set(by_id) != REQUIRED_ROLES:
        errors.append(
            f"角色必须恰好是 {sorted(REQUIRED_ROLES)}，当前 {sorted(by_id)}")

    for rid, role in by_id.items():
        for key in ("name", "prompt", "mission", "read_scope", "write_scope",
                    "mcp_tools", "motion", "handoffs", "escalates_to_human",
                    "evidence", "skills"):
            if key not in role:
                errors.append(f"{rid}: 缺字段 {key}")
        role_tools = role.get("mcp_tools") or []
        for tool in role_tools:
            if tool not in tools:
                errors.append(f"{rid}: 工具 {tool!r} 不在 rosclaw TOOLS 里")
            if tool in FORBIDDEN_TOOL_NAMES:
                errors.append(f"{rid}: 禁止把喷放工具 {tool!r} 放进工具面")
        motion = role.get("motion")
        if motion not in MOTION_VALUES:
            errors.append(f"{rid}: motion={motion!r} 非法")
        if motion in ("denied", "emergency_stop_only"):
            leaked = sorted(set(role_tools) & MOTION_TOOLS)
            if leaked:
                errors.append(f"{rid}: motion={motion} 却拥有运动工具 {leaked}")
        if motion == "emergency_stop_only":
            extra = sorted(set(role_tools) - REVIEWER_TOOLS)
            if extra:
                errors.append(f"{rid}: 评审者只能有 {sorted(REVIEWER_TOOLS)}，多出 {extra}")
        for key in ("read_scope", "write_scope"):
            for ref in role.get(key) or []:
                if not _path_ok(ref):
                    errors.append(f"{rid}: {key} 路径不存在 {ref!r}")
        handoffs = role.get("handoffs") or []
        if not handoffs:
            errors.append(f"{rid}: handoffs 为空")
        for target in handoffs:
            if target not in by_id:
                errors.append(f"{rid}: handoff 指向不存在的角色 {target!r}")
            if target == rid:
                errors.append(f"{rid}: 不允许 handoff 给自己")
        approvals = set(cfg.get("hard_boundaries", {}).get("human_approval") or [])
        for item in role.get("escalates_to_human") or []:
            if item not in approvals:
                errors.append(f"{rid}: 升级项 {item!r} 未登记在 human_approval")
        if not role.get("evidence"):
            errors.append(f"{rid}: evidence 为空（无法验收）")
        _check_prompt(role, tools, errors)
    return by_id, {r.get("id"): r for r in roles if isinstance(r, dict)}


def _check_skills(cfg, roles, tools, targets, skill_ids, errors):
    skills = cfg.get("skills")
    if not isinstance(skills, list):
        errors.append("skills 必须是列表")
        return {}
    by_id = {}
    for skill in skills:
        if not isinstance(skill, dict) or not skill.get("id"):
            errors.append(f"技能条目缺 id: {skill!r}")
            continue
        sid = skill["id"]
        if sid in by_id:
            errors.append(f"技能 id 重复: {sid}")
        by_id[sid] = skill

    for sid, skill in by_id.items():
        for key in ("name", "owners", "callable_by_agents", "mode",
                    "entrypoints", "evidence", "forbidden", "approval"):
            if key not in skill:
                errors.append(f"技能 {sid}: 缺字段 {key}")
        owners = skill.get("owners") or []
        for owner in owners:
            if owner not in roles:
                errors.append(f"技能 {sid}: owner {owner!r} 不是已定义角色")
        callable_by_agents = skill.get("callable_by_agents")
        if callable_by_agents is True and not owners:
            errors.append(f"技能 {sid}: Agent 可调用但没有 owner")
        if callable_by_agents is False and not skill.get("authority"):
            errors.append(f"技能 {sid}: Agent 不可调用时必须写 authority")
        modes = set(skill.get("mode") or [])
        if not modes or not modes <= SKILL_MODES:
            errors.append(f"技能 {sid}: mode={sorted(modes)} 非法")

        entry = skill.get("entrypoints") or {}
        if not isinstance(entry, dict):
            errors.append(f"技能 {sid}: entrypoints 必须是 map")
            entry = {}
        if not any(entry.get(k) for k in
                   ("mcp", "make", "scripts", "read", "openclaw_skill")):
            errors.append(f"技能 {sid}: entrypoints 为空")
        for tool in entry.get("mcp") or []:
            if tool not in tools:
                errors.append(f"技能 {sid}: MCP 工具 {tool!r} 不存在")
            if tool in FORBIDDEN_TOOL_NAMES:
                errors.append(f"技能 {sid}: 禁止引用喷放工具 {tool!r}")
        for target in entry.get("make") or []:
            if target not in targets:
                errors.append(f"技能 {sid}: make 目标 {target!r} 不存在")
        for script in entry.get("scripts") or []:
            if not _path_ok(script):
                errors.append(f"技能 {sid}: 脚本不存在 {script!r}")
        for ref in entry.get("read") or []:
            if not _path_ok(ref):
                errors.append(f"技能 {sid}: 读取路径不存在 {ref!r}")
        openclaw_skill = skill.get("openclaw_skill")
        if openclaw_skill and openclaw_skill not in skill_ids:
            errors.append(f"技能 {sid}: OpenClaw 技能 {openclaw_skill!r} 不存在")

        approval = skill.get("approval")
        if approval not in REQUIRED_APPROVALS | {"none", "insp_fire_exec_only"}:
            errors.append(f"技能 {sid}: approval={approval!r} 非法")
        skill_tools = set(entry.get("mcp") or [])
        if "real" in modes and (skill_tools & MOTION_TOOLS):
            if approval != "hardware_motion_outside_sim":
                errors.append(
                    f"技能 {sid}: 真机运动必须 approval=hardware_motion_outside_sim")

    # 喷放边界：这两个技能只用于登记“不可调用”，不是 Agent 入口。
    for sid, authority in (("mission_fire_align", "insp_fire_exec"),
                           ("mission_fire_discharge", "insp_fire_exec")):
        skill = by_id.get(sid)
        if not skill:
            errors.append(f"缺少边界技能 {sid}（用于说明喷放/对准不由 Agent 调用）")
            continue
        if skill.get("callable_by_agents") is not False:
            errors.append(f"{sid}: 必须 callable_by_agents=false")
        if skill.get("authority") != authority:
            errors.append(f"{sid}: authority 必须是 {authority}")
        if skill.get("entrypoints", {}).get("mcp"):
            errors.append(f"{sid}: 不允许登记任何 MCP 工具")
    return by_id


def _check_task_library(lib, roles, skills, tools, targets, errors):
    """任务库：五个域、任务卡字段、工具/路径/审批边界。"""
    if not isinstance(lib, dict):
        errors.append("task_library.yaml 必须是 map")
        return set(), 0
    domains = lib.get("domains")
    if not isinstance(domains, list):
        errors.append("task_library.domains 必须是列表")
        return set(), 0

    by_domain = {}
    task_ids = set()
    task_count = 0
    for domain in domains:
        if not isinstance(domain, dict) or not domain.get("id"):
            errors.append(f"任务库域条目缺 id: {domain!r}")
            continue
        did = domain["id"]
        if did in by_domain:
            errors.append(f"任务库域 id 重复: {did}")
        by_domain[did] = domain
        for key in ("name", "goal", "interfaces", "tasks"):
            if key not in domain:
                errors.append(f"域 {did}: 缺字段 {key}")
        tasks = domain.get("tasks")
        if not isinstance(tasks, list) or not tasks:
            errors.append(f"域 {did}: tasks 必须是非空列表")
            continue
        for task in tasks:
            if not isinstance(task, dict) or not task.get("id"):
                errors.append(f"域 {did}: 任务条目缺 id")
                continue
            tid = f"{did}.{task['id']}"
            if tid in task_ids:
                errors.append(f"任务 id 重复: {tid}")
            task_ids.add(tid)
            task_count += 1
            for key in ("name", "callable_by_agents", "owners", "mode", "risk",
                        "skill", "mcp_tools", "entrypoints", "preconditions",
                        "evidence", "rollback", "approval", "forbidden"):
                if key not in task:
                    errors.append(f"{tid}: 缺字段 {key}")
            owners = task.get("owners") or []
            for owner in owners:
                if owner not in roles:
                    errors.append(f"{tid}: owner {owner!r} 不是已定义角色")
            callable_by_agents = task.get("callable_by_agents")
            if not isinstance(callable_by_agents, bool):
                errors.append(f"{tid}: callable_by_agents 必须是 bool")
            if callable_by_agents is True and not owners:
                errors.append(f"{tid}: Agent 可调用但没有 owner")
            if callable_by_agents is False:
                if not task.get("authority"):
                    errors.append(f"{tid}: Agent 不可调用时必须写 authority")
                if task.get("mcp_tools"):
                    errors.append(f"{tid}: Agent 不可调用时不得登记 MCP 工具")
            skill = task.get("skill")
            if skill not in skills:
                errors.append(f"{tid}: 技能 {skill!r} 不存在")
            modes = set(task.get("mode") or [])
            if not modes or not modes <= SKILL_MODES:
                errors.append(f"{tid}: mode={sorted(modes)} 非法")
            risk = task.get("risk")
            if risk not in RISK_LEVELS:
                errors.append(f"{tid}: risk={risk!r} 非法")
            task_tools = task.get("mcp_tools") or []
            for tool in task_tools:
                if tool not in tools:
                    errors.append(f"{tid}: MCP 工具 {tool!r} 不存在")
                if tool in FORBIDDEN_TOOL_NAMES:
                    errors.append(f"{tid}: 禁止引用喷放工具 {tool!r}")
            entry = task.get("entrypoints")
            if not isinstance(entry, dict) or not entry:
                errors.append(f"{tid}: entrypoints 必须是非空 map")
                entry = {}
            extra = set(entry) - TASK_ENTRY_KEYS
            if extra:
                errors.append(f"{tid}: entrypoints 含未知键 {sorted(extra)}")
            if not any(entry.get(k) for k in TASK_ENTRY_KEYS):
                errors.append(f"{tid}: entrypoints 为空")
            for tool in entry.get("mcp") or []:
                if tool not in tools:
                    errors.append(f"{tid}: entrypoint MCP 工具 {tool!r} 不存在")
            for target in entry.get("make") or []:
                if target not in targets:
                    errors.append(f"{tid}: make 目标 {target!r} 不存在")
            for script in entry.get("scripts") or []:
                if not _path_ok(script):
                    errors.append(f"{tid}: 脚本不存在 {script!r}")
            for ref in entry.get("read") or []:
                if not _path_ok(ref):
                    errors.append(f"{tid}: 读取路径不存在 {ref!r}")
            for key in ("preconditions", "evidence", "rollback", "forbidden"):
                if not task.get(key):
                    errors.append(f"{tid}: {key} 不能为空")
            approval = task.get("approval")
            if approval not in REQUIRED_APPROVALS | {"none", "insp_fire_exec_only"}:
                errors.append(f"{tid}: approval={approval!r} 非法")
            if "real" in modes and (set(task_tools) & MOTION_TOOLS):
                if approval != "hardware_motion_outside_sim":
                    errors.append(
                        f"{tid}: 真机运动必须 approval=hardware_motion_outside_sim")

    if set(by_domain) != REQUIRED_DOMAINS:
        errors.append(
            f"任务库必须恰好覆盖 {sorted(REQUIRED_DOMAINS)}，当前 {sorted(by_domain)}")

    fire_tasks = [task for domain in by_domain.values()
                  for task in (domain.get("tasks") or [])
                  if isinstance(task, dict) and task.get("id") == "fire_discharge"]
    if len(fire_tasks) != 1:
        errors.append("任务库必须有且只有一个 fire_discharge 边界任务")
    else:
        fire = fire_tasks[0]
        if fire.get("callable_by_agents") is not False:
            errors.append("fire_discharge: 必须 callable_by_agents=false")
        if fire.get("authority") != "insp_fire_exec":
            errors.append("fire_discharge: authority 必须是 insp_fire_exec")
        if fire.get("mcp_tools"):
            errors.append("fire_discharge: 不得登记任何 MCP 工具")
        if fire.get("risk") != "critical":
            errors.append("fire_discharge: risk 必须是 critical")
    return set(by_domain), task_count


def _check_safety_policy(policy, team, targets, errors):
    """安全策略：三级执行、审批矩阵、沙箱层与事故停机入口。"""
    if not isinstance(policy, dict):
        errors.append("safety_policy.yaml 必须是 map")
        return
    levels = policy.get("execution_levels")
    if not isinstance(levels, dict) or set(levels) != EXECUTION_LEVELS:
        errors.append(
            f"execution_levels 必须恰好是 {sorted(EXECUTION_LEVELS)}，"
            f"当前 {sorted(levels) if isinstance(levels, dict) else levels!r}")
    else:
        for name, spec in levels.items():
            if not isinstance(spec, dict):
                errors.append(f"execution_levels.{name} 必须是 map")
                continue
            if not spec.get("description") or not spec.get("examples"):
                errors.append(f"execution_levels.{name} 缺 description/examples")

    hard = policy.get("hard_limits") or {}
    if not hard.get("source") or not _path_ok(hard.get("source")):
        errors.append("safety_policy.hard_limits.source 指向不存在的文件")
    if hard.get("duplicated_here") is not False:
        errors.append("safety_policy.hard_limits.duplicated_here 必须是 false")
    for match in THRESHOLD_KEY.finditer(_read(SAFETY_POLICY)):
        errors.append(f"safety_policy.yaml 不得复制安全阈值键: {match.group(0)}")

    forbidden = set(policy.get("forbidden_capabilities") or [])
    missing = sorted(REQUIRED_POLICY_FORBIDDEN - forbidden)
    if missing:
        errors.append(f"safety_policy.forbidden_capabilities 缺: {missing}")

    approvals = set((team.get("hard_boundaries") or {}).get("human_approval") or [])
    matrix = policy.get("approval_matrix")
    if not isinstance(matrix, list) or not matrix:
        errors.append("safety_policy.approval_matrix 必须是非空列表")
    else:
        for row in matrix:
            if not isinstance(row, dict):
                errors.append(f"approval_matrix 条目必须是 map: {row!r}")
                continue
            if not row.get("context") or not row.get("evidence"):
                errors.append(f"approval_matrix 条目缺 context/evidence: {row!r}")
            approval = row.get("approval")
            if approval not in approvals:
                errors.append(
                    f"approval_matrix: {approval!r} 不在 team.yaml human_approval")

    layers = policy.get("sandbox_layers")
    if not isinstance(layers, list):
        errors.append("safety_policy.sandbox_layers 必须是列表")
    else:
        layer_ids = {layer.get("id") for layer in layers if isinstance(layer, dict)}
        if layer_ids != {"sim", "hil", "real"}:
            errors.append(
                f"sandbox_layers 必须恰好是 sim/hil/real，当前 {sorted(layer_ids)}")
        for layer in layers:
            if not isinstance(layer, dict):
                errors.append(f"sandbox 条目必须是 map: {layer!r}")
                continue
            lid = layer.get("id")
            if not layer.get("purpose") or not layer.get("exit_criteria"):
                errors.append(f"sandbox {lid}: purpose/exit_criteria 不能为空")
            entry = layer.get("entrypoints") or {}
            if not isinstance(entry, dict) or not entry:
                errors.append(f"sandbox {lid}: entrypoints 为空")
                continue
            for target in entry.get("make") or []:
                if target not in targets:
                    errors.append(f"sandbox {lid}: make 目标 {target!r} 不存在")
            for script in entry.get("scripts") or []:
                if not _path_ok(script):
                    errors.append(f"sandbox {lid}: 脚本不存在 {script!r}")
            for ref in entry.get("read") or []:
                if not _path_ok(ref):
                    errors.append(f"sandbox {lid}: 读取路径不存在 {ref!r}")

    incident = policy.get("incident_response") or {}
    stops = incident.get("stop_paths") or []
    for required in ("emergency_stop", "/fire/estop"):
        if required not in stops:
            errors.append(
                f"safety_policy.incident_response.stop_paths 缺 {required!r}")
    if incident.get("restart_path") != "host/hermes_ops.sh":
        errors.append(
            "safety_policy.incident_response.restart_path 必须是 host/hermes_ops.sh")
    for key in ("release_flow", "recovery_checklist"):
        ref = policy.get(key)
        if not ref or not _path_ok(ref):
            errors.append(f"safety_policy.{key} 指向不存在的文件: {ref!r}")


def _check_evolution(policy, errors):
    """受控迭代必须有界、隔离、可审计，且不能借记忆自行扩权。"""
    if not isinstance(policy, dict):
        errors.append("evolution_policy.yaml 必须是 map")
        return
    if policy.get("scope") != "bounded-agent-evolution" or policy.get("local_only") is not True:
        errors.append("evolution_policy 必须是 local_only 的 bounded-agent-evolution")

    autonomy = policy.get("autonomy") or {}
    expected_autonomy = {
        "observe": "auto", "plan": "auto", "implement": "confirm",
        "verify": "auto", "review": "reviewer_required",
        "merge": "human", "deploy": "human",
    }
    if autonomy != expected_autonomy:
        errors.append("evolution autonomy 必须保持观察/计划自动、实现确认、评审与人工合并部署")

    workspace = policy.get("workspace") or {}
    if workspace.get("main_checkout") != "read_only":
        errors.append("evolution workspace.main_checkout 必须是 read_only")
    if workspace.get("implementation") != "git_worktree":
        errors.append("evolution workspace.implementation 必须是 git_worktree")
    if workspace.get("human_merge_required") is not True:
        errors.append("evolution 必须要求人工合并")
    if workspace.get("human_deploy_required") is not True:
        errors.append("evolution 必须要求人工部署")

    budget = policy.get("change_budget") or {}
    if budget.get("max_objectives") != 1:
        errors.append("evolution 每轮必须只有一个目标")
    for key in ("max_files", "max_iterations", "max_failed_verifications",
                "max_command_seconds"):
        value = budget.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            errors.append(f"evolution change_budget.{key} 必须是正整数")
    if budget.get("stop_on_same_failure") is not True:
        errors.append("evolution 必须在同一失败指纹重复时停止")

    gates = policy.get("gates") or {}
    allowed = set(gates.get("allowed") or [])
    fixed = {"static", "smoke", "team", "engineer"}
    if allowed != fixed:
        errors.append(f"evolution gates.allowed 必须恰好是 {sorted(fixed)}")
    if not set(gates.get("default") or []) <= allowed or not gates.get("default"):
        errors.append("evolution gates.default 必须是 allowed 的非空子集")
    if set(gates.get("manual_only") or []) & allowed:
        errors.append("evolution 人工交付门禁不得进入自动 verify 白名单")

    write_scope = policy.get("write_scope") or {}
    protected = set(write_scope.get("protected") or [])
    required_protected = {
        "src/rosclaw/config/safety_config.yaml",
        "src/rosclaw/src/safety_validator.cpp",
        "src/insp_fire_exec/insp_fire_exec/fire_exec.py",
        "config/agents/team.yaml", "config/agents/safety_policy.yaml",
        "host/hermes_config.host.yaml", "config/openclaw.json.example",
    }
    if not required_protected <= protected:
        errors.append("evolution protected 缺少安全链或 Agent 活配置保护路径")
    if "data/logs/" not in set(write_scope.get("direct_write_forbidden") or []):
        errors.append("evolution 必须禁止绕过 CLI 直接写 data/logs/")

    evidence = policy.get("evidence") or {}
    if evidence.get("root") != "data/logs/evolution/":
        errors.append("evolution 证据根目录必须是 data/logs/evolution/")
    required_evidence = {
        "objective", "base_commit", "changed_files", "gate_logs",
        "review", "remaining_risks", "rollback",
    }
    if not required_evidence <= set(evidence.get("required") or []):
        errors.append("evolution evidence.required 缺少可复算字段")

    memory = policy.get("memory") or {}
    if memory.get("path") != "data/logs/evolution/lessons.jsonl":
        errors.append("evolution 候选经验必须写运行期 lessons.jsonl")
    if memory.get("format") != "jsonl":
        errors.append("evolution 候选经验格式必须是 jsonl")
    if memory.get("promotion") != "reviewer_and_human_approval":
        errors.append("evolution 经验晋升必须经 reviewer 与人工批准")
    if memory.get("store_secrets") is not False:
        errors.append("evolution memory.store_secrets 必须显式为 false")

    forbidden = set(policy.get("forbidden_actions") or [])
    required_forbidden = {
        "auto_merge", "git_push", "remote_deploy", "real_motion",
        "fire_discharge", "raw_ros_cli", "secret_write", "unbounded_loop",
        "dependency_install", "live_agent_config_edit",
    }
    if not required_forbidden <= forbidden:
        errors.append("evolution forbidden_actions 缺少合并/部署/运动/密钥/无界循环禁令")
    stops = set(policy.get("stop_conditions") or [])
    if not {"same_failure_fingerprint_twice", "change_budget_exceeded",
            "remote_model_or_secret_egress_detected"} <= stops:
        errors.append("evolution stop_conditions 缺少失败指纹/预算/外发停止条件")

    references = policy.get("references") or []
    by_ref = {item.get("id"): item for item in references if isinstance(item, dict)}
    expected_refs = {"champ", "quadruped_ros2_control", "legged_gym",
                     "isaaclab", "unitree_ros2", "navigation2"}
    if set(by_ref) != expected_refs:
        errors.append("evolution references 必须覆盖六个已审定上游项目")
    for rid, item in by_ref.items():
        if not str(item.get("url", "")).startswith("https://github.com/"):
            errors.append(f"evolution reference {rid} 必须指向 GitHub 官方仓库")
        if not item.get("adopt") or not item.get("avoid"):
            errors.append(f"evolution reference {rid} 必须同时写 adopt/avoid")

    if not os.path.isfile(EVOLUTION_PLAYBOOK) or not os.path.isfile(EVOLVE_CLI):
        errors.append("缺少 evolution_playbook.md 或 host/hermes_evolve.py")
        return
    playbook = _read(EVOLUTION_PLAYBOOK)
    for anchor in ("make hermes-evolve", "audit", "scan", "brief", "verify",
                   "record", "lessons", "git worktree", "pending_reviewer_and_human",
                   "reviewer", "人工"):
        if anchor not in playbook:
            errors.append(f"evolution_playbook.md 缺少锚点 {anchor!r}")
    cli = _read(EVOLVE_CLI)
    for anchor in ("_GATE_COMMANDS", "subprocess.run", "append_jsonl",
                   "pending_reviewer_and_human", "_runtime_path"):
        if anchor not in cli:
            errors.append(f"hermes_evolve.py 缺少锚点 {anchor!r}")
    for path in (EVOLUTION_PLAYBOOK, EVOLVE_CLI):
        for label, pattern in RISKY_PATTERNS:
            if pattern.search(_read(path)):
                errors.append(f"{os.path.relpath(path, WS)} 出现危险写法 {label!r}")


def _check_runtime_acl(cfg, roles, tools, errors):
    """五角色 → Hermes profile 的映射必须存在且不越权。

    作用: 把 `team.yaml` 里“治理约束”的角色工具面，落到可安装的 profile 文件。
    这不是运行时 ACL（Hermes 单进程，profile 是安装期选择），但至少让“只读角色
    拿不到运动工具”成为配置事实，而不是一句提示词。
    """
    acl = cfg.get("runtime_acl")
    if not isinstance(acl, dict):
        errors.append("缺 runtime_acl（五角色 → Hermes profile 映射）")
        return
    profiles = acl.get("profiles") or {}
    role_map = acl.get("role_map") or {}
    wanted = {"readonly", "reviewer", "engineer"}
    if set(profiles) != wanted:
        errors.append(f"runtime_acl.profiles 必须是 {sorted(wanted)}，实得 {sorted(profiles)}")
    if set(role_map) != REQUIRED_ROLES:
        errors.append(f"runtime_acl.role_map 必须覆盖五角色，实得 {sorted(role_map)}")
    for role, profile in role_map.items():
        if profile not in profiles:
            errors.append(f"runtime_acl: {role} → 未定义 profile {profile!r}")
    seen = {}
    for name, ref in profiles.items():
        path = os.path.join(WS, ref)
        if not os.path.isfile(path):
            errors.append(f"runtime_acl.profiles.{name} 文件不存在: {ref}")
            continue
        data = _load_yaml(path) or {}
        include = ((data.get("rosclaw") or {}).get("tools") or {}).get("include")
        if not isinstance(include, list) or not include:
            errors.append(f"profile {name} 缺少 rosclaw.tools.include")
            continue
        unknown = sorted(set(include) - set(tools))
        if unknown:
            errors.append(f"profile {name} 含未知工具 {unknown}")
        if set(include) & FORBIDDEN_TOOL_NAMES:
            errors.append(f"profile {name} 含喷放工具（永远不在工具面内）")
        if name == "readonly" and set(include) & (MOTION_TOOLS | {"emergency_stop"}):
            errors.append("readonly profile 不得包含运动/急停工具")
        if name == "reviewer" and set(include) & MOTION_TOOLS:
            errors.append("reviewer profile 只允许急停，不得包含运动工具")
        if name == "engineer" and set(include) != set(tools):
            errors.append("engineer profile 必须是 10 工具全量（默认不收窄）")
        seen[name] = len(include)


def _check_release_docs(errors):
    """发布/恢复清单必须覆盖门禁锚点，且不得出现危险写法。"""
    checks = {
        RELEASE_FLOW: ("make gate", "make hil", "TEAM_CHECK_OK",
                       "safety_violations=0", "rollback", "release_signoff",
                       "host/hermes_ops.sh", "make clean-pyc"),
        RECOVERY: ("emergency_stop", "/fire/estop", "host/hermes_ops.sh",
                   "fire_audit.jsonl", "make diag", "make gate", "make hil",
                   "rollback", "人工"),
    }
    for path, anchors in checks.items():
        rel = os.path.relpath(path, WS)
        if not os.path.isfile(path):
            errors.append(f"缺少 {rel}")
            continue
        text = _read(path)
        for anchor in anchors:
            if anchor not in text:
                errors.append(f"{rel} 缺少锚点 {anchor!r}")
        for label, pattern in RISKY_PATTERNS:
            if pattern.search(text):
                errors.append(f"{rel} 出现危险写法 {label!r}")


def _check_manifest(cfg, hermes, openclaw, tools, targets, skill_ids, errors):
    if cfg.get("version") is None:
        errors.append("缺 version")
    entry = cfg.get("entry") or {}
    if entry.get("runtime") != "openclaw":
        errors.append("entry.runtime 必须是 openclaw（对外入口/渠道/会话/鉴权）")
    orchestrator = cfg.get("orchestrator") or {}
    if orchestrator.get("runtime") != "hermes":
        errors.append("orchestrator.runtime 必须是 hermes（拆解/委派/记忆）")
    if orchestrator.get("mcp_servers") != ["rosclaw"]:
        errors.append("orchestrator.mcp_servers 必须恰好是 [rosclaw]")

    servers = hermes.get("mcp_servers") or {}
    if set(servers) != {"rosclaw"}:
        errors.append(f"Hermes 配置的 mcp_servers 必须恰好是 rosclaw，当前 {sorted(servers)}")
    rosclaw = servers.get("rosclaw") or {}
    if rosclaw.get("command") != "docker":
        errors.append("Hermes rosclaw.command 必须是 docker")
    args = rosclaw.get("args") or []
    if args[:2] != ["exec", "-i"] or "rosclaw-mcp" not in args:
        errors.append(f"Hermes rosclaw.args 不再是 stdio 契约: {args}")

    delegation = orchestrator.get("delegation") or {}
    hermes_delegation = hermes.get("delegation") or {}
    if delegation.get("max_depth") != hermes_delegation.get("max_spawn_depth"):
        errors.append(
            "团队 delegation.max_depth 与 Hermes delegation.max_spawn_depth 不一致: "
            f"{delegation.get('max_depth')} != {hermes_delegation.get('max_spawn_depth')}")

    feishu_team = ((entry.get("channels") or {}).get("feishu") or {}).get("enabled")
    feishu_openclaw = (((openclaw.get("channels") or {}).get("feishu") or {})
                       .get("enabled"))
    feishu_hermes = (((hermes.get("platforms") or {}).get("feishu") or {})
                     .get("enabled"))
    if not (feishu_team is False and feishu_openclaw is False
            and feishu_hermes is False):
        errors.append(
            "飞书必须三处都显式关闭（team / OpenClaw / Hermes）: "
            f"team={feishu_team} openclaw={feishu_openclaw} hermes={feishu_hermes}")

    boundaries = cfg.get("hard_boundaries") or {}
    if boundaries.get("mcp_tool_count") != len(tools):
        errors.append(
            f"mcp_tool_count={boundaries.get('mcp_tool_count')} 与实际 {len(tools)} 不一致")
    if boundaries.get("fire_owner") != "insp_fire_exec":
        errors.append("fire_owner 必须是 insp_fire_exec")
    if boundaries.get("fire_exit") != "/fire/module_hw":
        errors.append("fire_exit 必须是 /fire/module_hw")
    forbidden = set(boundaries.get("forbidden_agent_capabilities") or [])
    for item in ("fire_trigger", "fire_module_hw", "raw_ros_cli",
                 "direct_cmd_vel", "safety_threshold_edit"):
        if item not in forbidden:
            errors.append(f"forbidden_agent_capabilities 缺 {item!r}")
    approvals = set(boundaries.get("human_approval") or [])
    missing = sorted(REQUIRED_APPROVALS - approvals)
    if missing:
        errors.append(f"human_approval 缺人工审批点: {missing}")
    if not boundaries.get("rules"):
        errors.append("hard_boundaries.rules 为空")

    kit = cfg.get("project_kit")
    if not isinstance(kit, dict):
        errors.append("缺 project_kit（任务库/安全策略/发布/恢复的入口）")
        return
    for key, expected in (("task_library", TASK_LIB),
                          ("safety_policy", SAFETY_POLICY),
                          ("release_flow", RELEASE_FLOW),
                          ("recovery_checklist", RECOVERY),
                          ("evolution_policy", EVOLUTION_POLICY),
                          ("evolution_playbook", EVOLUTION_PLAYBOOK)):
        ref = kit.get(key)
        if not ref:
            errors.append(f"project_kit.{key} 为空")
        elif os.path.normpath(os.path.join(WS, ref)) != os.path.normpath(expected):
            errors.append(
                f"project_kit.{key} 必须指向 {os.path.relpath(expected, WS)}，"
                f"当前 {ref!r}")


def _check_kickoff(roles, errors):
    if not os.path.isfile(KICKOFF):
        errors.append("缺少 config/agents/kickoff.md")
        return
    text = _read(KICKOFF)
    for rid in REQUIRED_ROLES:
        if rid not in text:
            errors.append(f"kickoff.md 没有出现角色 {rid}")
    for anchor in ("make hermes-team", "TEAM_CHECK_OK", "feishu",
                   "/fire/module_hw", "六级联锁", "人工审批"):
        if anchor not in text:
            errors.append(f"kickoff.md 缺少锚点 {anchor!r}")
    for label, pattern in RISKY_PATTERNS:
        if pattern.search(text):
            errors.append(f"kickoff.md 出现危险写法 {label!r}")


def _check_text_files(errors):
    """提示词已在 _check_prompt 里逐份扫过；这里只扫真源与启动单，避免重复报错。"""
    for path in (TEAM, KICKOFF):
        if not os.path.isfile(path):
            continue
        text = _read(path)
        for label, pattern in RISKY_PATTERNS:
            if pattern.search(text):
                errors.append(f"{os.path.relpath(path, WS)} 出现危险写法 {label!r}")


def check():
    errors = []
    try:
        cfg = _load_yaml(TEAM)
        task_lib = _load_yaml(TASK_LIB)
        safety_policy = _load_yaml(SAFETY_POLICY)
        evolution_policy = _load_yaml(EVOLUTION_POLICY)
        hermes = _load_yaml(HERMES_CFG)
        skill_ids = _openclaw_skill_ids()
        tools = _tools_in_mcp_node()
        targets = _make_targets()
        with open(OPENCLAW, encoding="utf-8") as fh:
            openclaw = json.load(fh)
    except (OSError, ValueError, yaml.YAMLError, AssertionError) as exc:
        return None, [f"读取真源失败: {exc}"]

    _check_manifest(cfg, hermes, openclaw, tools, targets, skill_ids, errors)
    roles, _ = _check_roles(cfg, tools, errors)
    _check_runtime_acl(cfg, roles, tools, errors)
    skills = _check_skills(cfg, roles, tools, targets, skill_ids, errors)
    for rid, role in roles.items():
        for sid in role.get("skills") or []:
            skill = skills.get(sid)
            if not skill:
                errors.append(f"{rid}: 引用了不存在的技能 {sid!r}")
            elif rid not in (skill.get("owners") or []):
                errors.append(f"{rid}: 技能 {sid} 的 owners 不含该角色")
    domains, tasks = _check_task_library(
        task_lib, roles, skills, tools, targets, errors)
    _check_safety_policy(safety_policy, cfg, targets, errors)
    _check_evolution(evolution_policy, errors)
    _check_release_docs(errors)
    _check_kickoff(roles, errors)
    _check_text_files(errors)
    return {"roles": len(roles), "skills": len(skills),
            "tools": len(tools), "targets": len(targets),
            "domains": len(domains), "tasks": tasks}, errors


def _export_prompt(role_id):
    cfg = _load_yaml(TEAM)
    role = next((r for r in cfg.get("roles") or []
                 if isinstance(r, dict) and r.get("id") == role_id), None)
    if not role:
        print(f"FAIL 未知角色: {role_id}", file=sys.stderr)
        return 2
    path = os.path.join(WS, role.get("prompt", ""))
    if not os.path.isfile(path):
        print(f"FAIL 提示词不存在: {path}", file=sys.stderr)
        return 2
    print(f"# 角色提示词: {role_id} ({role.get('name')})")
    print()
    print(_read(path).rstrip())
    print()
    print("## 任务输入（由协调者填写）")
    print()
    for field in ("objective", "inputs", "constraints", "acceptance",
                  "evidence", "escalation"):
        print(f"- {field}:")
    return 0


def _list_team():
    cfg = _load_yaml(TEAM)
    print("ROLES")
    for role in cfg.get("roles") or []:
        tools = ", ".join(role.get("mcp_tools") or [])
        print(f"  {role.get('id'):12s} {role.get('name'):8s} "
              f"motion={role.get('motion'):32s} tools=[{tools}]")
    print("SKILLS")
    for skill in cfg.get("skills") or []:
        print(f"  {skill.get('id'):26s} callable={skill.get('callable_by_agents')} "
              f"owners={skill.get('owners')}")
    lib = _load_yaml(TASK_LIB)
    print("TASKS")
    for domain in lib.get("domains") or []:
        print(f"  [{domain.get('id')}] {domain.get('name')}")
        for task in domain.get("tasks") or []:
            print(f"    {task.get('id'):26s} callable={task.get('callable_by_agents')} "
                  f"risk={task.get('risk'):8s} owners={task.get('owners')}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--prompt", metavar="ROLE",
                    help="导出某角色提示词（只打印，不执行）")
    ap.add_argument("--list", action="store_true", help="列出角色与技能")
    args = ap.parse_args()

    if args.prompt:
        return _export_prompt(args.prompt)
    if args.list:
        return _list_team()

    summary, errors = check()
    if errors:
        for err in errors:
            print(f"[FAIL] {err}")
        print(f"TEAM_CHECK_FAIL {len(errors)}")
        return 1
    print("TEAM_CHECK_OK roles={roles} skills={skills} mcp_tools={tools} "
          "make_targets={targets} domains={domains} tasks={tasks}".format(**summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
