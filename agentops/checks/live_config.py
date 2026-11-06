"""本机 Agent 活配置语义核对（只读）。

静态用例证明模板自洽，证明不了 `~/.openclaw` / `~/.hermes` 已经收敛。
本模块把“应该是什么样”写成纯函数：

    python3 -m agentops.checks.live_config            # 内置夹具自测（CI/冒烟）
    python3 -m agentops.checks.live_config --live     # 核对本机，不依赖仓库模板

采集边界
    * OpenClaw 只用 `openclaw config get <dotpath>` 与 `openclaw mcp list`，
      只取模型引用、白名单、sandbox/exec、MCP 开关等非密字段；
    * Hermes 只用 `hermes mcp list` / `hermes profile list` 的表格输出；
    * SOUL / skills / tick 只看文件是否在位，不读正文；
    * 不打印 apiKey / appSecret / token；输出只有规则名与路径。

`--live` 缺 openclaw 或 hermes 时返回 3（SKIP），不会冒充通过。
退出码: 0 = 无 error（warning 不拦）/ 1 = 有 error / 3 = 采集失败
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from urllib.parse import urlparse

from agentops.checks.mcp_surface import (
    MCP_TOOLS, OPENCLAW_AGENT_CORE_TOOLS, OPENCLAW_AGENT_FORBIDDEN_TOOLS,
    OPENCLAW_MCP_PREFIX)

ROLES = ("coordinator", "architect", "engineer", "reviewer", "documenter")
HERMES_MODEL = "qwen3.5:9b-64k"
OLLAMA_TAGS = "http://127.0.0.1:11434/api/tags"
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
ALLOWED_MCP = {"rosclaw", "infer_switch", "hermes"}
REQUIRED_PATROL = set(OPENCLAW_AGENT_CORE_TOOLS) | {
    OPENCLAW_MCP_PREFIX + tool for tool in MCP_TOOLS}
FORBIDDEN_PATROL = set(OPENCLAW_AGENT_FORBIDDEN_TOOLS)
SAFE_EXEC = {"ask", "deny"}
SAFE_SANDBOX = {"non-main", "all"}
HERMES_SKILLS = ("inspect_patrol", "hermes_dispatch")


class CollectError(RuntimeError):
    pass


def split_model_ref(ref):
    if not isinstance(ref, str) or "/" not in ref:
        return None, None
    provider, model = ref.split("/", 1)
    return (provider, model) if provider and model else (None, None)


def _is_local(base_url):
    if not isinstance(base_url, str):
        return False
    return (urlparse(base_url).hostname or "") in LOCAL_HOSTS


def check_openclaw(facts, hermes_available=False):
    """返回 (errors, warnings)。facts 由 `collect_openclaw()` 或夹具提供。"""
    errors, warnings = [], []
    providers = facts.get("providers") or {}
    primary = facts.get("primary")
    fallbacks = facts.get("fallbacks") or []
    utility = facts.get("utility")

    provider, model = split_model_ref(primary)
    if not provider:
        errors.append(f"primary 不是 provider/model 形式: {primary!r}")
    else:
        spec = providers.get(provider)
        if not isinstance(spec, dict):
            errors.append(f"primary 的 provider 未声明: {provider}")
        else:
            if not _is_local(spec.get("baseUrl")):
                errors.append(
                    f"{provider}.baseUrl 不是回环地址: {spec.get('baseUrl')!r}")
            if model not in (spec.get("models") or []):
                errors.append(f"{provider} 未声明模型 {model}")

    for ref in fallbacks + ([utility] if utility else []):
        fb_provider, fb_model = split_model_ref(ref)
        if not fb_provider:
            errors.append(f"模型引用不合法: {ref!r}")
            continue
        spec = providers.get(fb_provider)
        if not isinstance(spec, dict):
            errors.append(f"模型引用指向未声明的 provider: {ref}")
        elif not _is_local(spec.get("baseUrl")):
            errors.append(f"模型引用指向远端端点（会话可能外发）: {ref}")
        elif fb_model not in (spec.get("models") or []):
            errors.append(f"{fb_provider} 未声明模型 {fb_model}")

    local_models = facts.get("local_models")
    if provider == "ollama" and model:
        if local_models is None:
            errors.append(f"Ollama 端点不可达，无法确认 {model} 在位")
        elif model not in set(local_models):
            errors.append(f"Ollama 端点没有 {model}（primary 会指向死模型）")

    mode = facts.get("sandbox_mode")
    if mode not in SAFE_SANDBOX:
        errors.append(f"sandbox.mode={mode!r}，应为 non-main/all")
    also_allow = facts.get("sandbox_also_allow") or []
    if mode in SAFE_SANDBOX and "bundle-mcp" not in also_allow:
        errors.append("tools.sandbox.tools.alsoAllow 缺 bundle-mcp，"
                      "沙箱回合会静默过滤 rosclaw 工具")

    for label, value in (("tools.exec.mode", facts.get("global_exec")),
                         ("patrol.tools.exec.mode", facts.get("patrol_exec"))):
        if value is not None and value not in SAFE_EXEC:
            errors.append(f"{label}={value!r}，应为 ask/deny")

    allow = set(facts.get("patrol_allow") or [])
    missing = sorted(REQUIRED_PATROL - allow)
    forbidden = sorted(FORBIDDEN_PATROL & allow)
    extras = sorted(allow - REQUIRED_PATROL - FORBIDDEN_PATROL)
    if missing:
        errors.append(f"patrol 白名单缺工具: {missing}")
    if forbidden:
        errors.append(f"patrol 白名单出现宽面工具: {forbidden}")
    if extras:
        warnings.append(f"patrol 白名单有额外工具，确认是否必要: {extras}")

    servers = set(facts.get("mcp_servers") or [])
    unknown = sorted(servers - ALLOWED_MCP)
    if unknown:
        warnings.append(f"出现未登记的 MCP server（需提案+审批）: {unknown}")
    enabled = facts.get("mcp_enabled") or {}
    if not enabled.get("rosclaw"):
        errors.append("mcp.servers.rosclaw 未启用，机器人工具面缺失")
    if enabled.get("hermes") and not hermes_available:
        errors.append("mcp.servers.hermes 已启用；派单只走 exec 白名单，"
                      "确需开启用 --hermes-available")
    return errors, warnings


def check_hermes(facts):
    """返回 (errors, warnings)。facts 由 `collect_hermes()` 或夹具提供。"""
    errors, warnings = [], []
    servers = set(facts.get("mcp_servers") or [])
    if servers != {"rosclaw"}:
        errors.append(f"Hermes mcp_servers 必须恰好 rosclaw，实得 {sorted(servers)}")

    profiles = facts.get("profiles") or {}
    for role in ROLES:
        model = profiles.get(role)
        if not model:
            errors.append(f"Hermes 缺项目角色 profile: {role}")
        elif model != HERMES_MODEL:
            errors.append(f"{role} profile 模型 {model!r}，应为 {HERMES_MODEL}")

    if not facts.get("soul_global"):
        errors.append("缺全局 SOUL.md: ~/.hermes/SOUL.md")
    for role in ROLES:
        if not (facts.get("soul_roles") or {}).get(role):
            errors.append(f"缺角色 SOUL.md: ~/.hermes/profiles/{role}/SOUL.md")

    for skill in HERMES_SKILLS:
        if not (facts.get("skills") or {}).get(skill):
            errors.append(f"缺技能: ~/.openclaw/skills/{skill}/SKILL.md")

    if not facts.get("tick_script"):
        errors.append("缺定时派单脚本: ~/.openclaw/scripts/agent_loop_tick.py")
    cron = facts.get("cron_text") or ""
    if "agent_loop_tick.py" not in cron:
        errors.append("crontab 没有 agent_loop_tick.py 定时派单")
    elif "# INSP agent-loop-tick" not in cron and "# LEGION-TICK" not in cron:
        # 两个 marker 任一在场即算「这条 tick 有人认领」：军团 script 档用
        # '# LEGION-TICK <slug>'，且同一战线只准一行（两个安装器各自幂等会装出双 tick）。
        warnings.append("tick 定时任务缺标记注释（# INSP agent-loop-tick 或 # LEGION-TICK）")
    if "heartbeat" in cron or "task-queue.json" in cron:
        warnings.append("crontab 仍有旧 heartbeat/队列派单，可能与 tick 重复")
    return errors, warnings


def _oc_get(dotpath):
    try:
        proc = subprocess.run(
            ["openclaw", "config", "get", dotpath],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CollectError(f"openclaw config get {dotpath}: {exc}") from exc
    if proc.returncode != 0:
        raise CollectError(
            f"openclaw config get {dotpath} rc={proc.returncode}: "
            f"{proc.stderr.strip()[:200]}")
    raw = proc.stdout.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def _run(argv, timeout=30):
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CollectError(f"{' '.join(argv)}: {exc}") from exc
    if proc.returncode != 0:
        raise CollectError(f"{' '.join(argv)} rc={proc.returncode}")
    return proc.stdout


def collect_openclaw():
    primary = _oc_get("agents.defaults.model.primary")
    fallbacks = _oc_get("agents.defaults.model.fallbacks") or []
    utility = _oc_get("agents.defaults.utilityModel") or None
    refs = [primary, utility] + list(fallbacks)
    providers = {}
    for provider in {split_model_ref(ref)[0] for ref in refs}:
        if not provider:
            continue
        base = _oc_get(f"models.providers.{provider}.baseUrl")
        models = _oc_get(f"models.providers.{provider}.models") or []
        providers[provider] = {
            "baseUrl": base,
            "models": [m.get("id") for m in models if isinstance(m, dict)],
        }

    servers = []
    for line in _run(["openclaw", "mcp", "list"]).splitlines():
        match = re.match(r"^-\s+([A-Za-z0-9_.-]+)\s*$", line)
        if match:
            servers.append(match.group(1))

    return {
        "primary": primary,
        "fallbacks": fallbacks,
        "utility": utility,
        "providers": providers,
        "sandbox_mode": _oc_get("agents.defaults.sandbox.mode"),
        "sandbox_also_allow": _oc_get("tools.sandbox.tools.alsoAllow") or [],
        "global_exec": _oc_get("tools.exec.mode"),
        "patrol_allow": _oc_get("agents.entries.patrol_commander.tools.allow") or [],
        "patrol_exec": _oc_get("agents.entries.patrol_commander.tools.exec.mode"),
        "mcp_servers": servers,
        "mcp_enabled": {
            "rosclaw": bool(_oc_get("mcp.servers.rosclaw.enabled")),
            "hermes": bool(_oc_get("mcp.servers.hermes.enabled")),
        },
        "local_models": _ollama_models(),
    }


def _ollama_models():
    """端点不可达返回 None（由 check_openclaw 报成漂移，而不是整体 SKIP）。"""
    try:
        with urllib.request.urlopen(OLLAMA_TAGS, timeout=5) as resp:
            data = json.load(resp)
    except Exception:  # noqa: BLE001 - 端点不可达是一种待报告的事实
        return None
    return [m.get("name") for m in data.get("models") or [] if isinstance(m, dict)]


def _parse_hermes_table(text):
    rows = []
    for line in text.splitlines():
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        if not clean or clean.startswith(("Warning:", "Name", "─", "Profile")):
            continue
        rows.append(clean)
    return rows


def collect_hermes():
    mcp_text = _run(["hermes", "mcp", "list"])
    servers = []
    for row in _parse_hermes_table(mcp_text):
        name = row.split()[0]
        if name != "MCP":
            servers.append(name)

    profiles = {}
    for row in _parse_hermes_table(_run(["hermes", "profile", "list"])):
        parts = row.split()
        name = parts[0].lstrip("◆")
        if name in ROLES and len(parts) > 1:
            profiles[name] = parts[1]

    soul_roles = {
        role: os.path.isfile(os.path.expanduser(
            f"~/.hermes/profiles/{role}/SOUL.md"))
        for role in ROLES}
    skills = {
        skill: os.path.isfile(os.path.expanduser(
            f"~/.openclaw/skills/{skill}/SKILL.md"))
        for skill in HERMES_SKILLS}
    try:
        cron_text = subprocess.run(
            ["crontab", "-l"], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CollectError(f"crontab -l: {exc}") from exc

    return {
        "mcp_servers": servers,
        "profiles": profiles,
        "soul_global": os.path.isfile(os.path.expanduser("~/.hermes/SOUL.md")),
        "soul_roles": soul_roles,
        "skills": skills,
        "tick_script": os.path.isfile(os.path.expanduser(
            "~/.openclaw/scripts/agent_loop_tick.py")),
        "cron_text": cron_text,
    }


def _fixture_openclaw():
    return {
        "primary": "ollama/qwen3.5:9b-64k",
        "fallbacks": [],
        "utility": "ollama/qwen3.5:9b-64k",
        "providers": {"ollama": {
            "baseUrl": "http://127.0.0.1:11434/v1",
            "models": ["qwen3.5:9b-64k"],
        }},
        "sandbox_mode": "non-main",
        "sandbox_also_allow": ["bundle-mcp"],
        "global_exec": "ask",
        "patrol_allow": sorted(REQUIRED_PATROL),
        "patrol_exec": "ask",
        "mcp_servers": ["hermes", "infer_switch", "rosclaw"],
        "mcp_enabled": {"rosclaw": True, "hermes": False},
        "local_models": ["qwen3.5:9b-64k"],
    }


def _fixture_hermes():
    return {
        "mcp_servers": ["rosclaw"],
        "profiles": {role: HERMES_MODEL for role in ROLES},
        "soul_global": True,
        "soul_roles": {role: True for role in ROLES},
        "skills": {skill: True for skill in HERMES_SKILLS},
        "tick_script": True,
        "cron_text": "*/30 * * * * /usr/bin/python3 "
                     "/home/x/.openclaw/scripts/agent_loop_tick.py "
                     "--project-root /srv/projects/inspect_robot_ws "
                     "# INSP agent-loop-tick\n",
    }


def _self_test():
    oc_errors, oc_warnings = check_openclaw(_fixture_openclaw())
    h_errors, h_warnings = check_hermes(_fixture_hermes())
    failures = []
    if oc_errors or oc_warnings:
        failures.append(f"converged OpenClaw fixture 不干净: {oc_errors} {oc_warnings}")
    if h_errors or h_warnings:
        failures.append(f"converged Hermes fixture 不干净: {h_errors} {h_warnings}")

    bad_oc = _fixture_openclaw()
    bad_oc.update({
        "fallbacks": ["bailian/qwen3.5-plus"],
        "providers": {"ollama": _fixture_openclaw()["providers"]["ollama"],
                      "bailian": {"baseUrl": "https://dashscope.aliyuncs.com/v1",
                                  "models": ["qwen3.5-plus"]}},
        "sandbox_mode": "off",
        "sandbox_also_allow": [],
        "global_exec": "full",
        "patrol_allow": ["exec", "read", "browser"],
        "mcp_enabled": {"rosclaw": False, "hermes": True},
    })
    oc_errors, _ = check_openclaw(bad_oc)
    for token in ("远端端点", "sandbox.mode", "tools.exec.mode",
                  "缺工具", "宽面工具", "rosclaw 未启用", "hermes 已启用"):
        if not any(token in err for err in oc_errors):
            failures.append(f"漂移夹具没有被抓出: {token}")

    bad_bundle = _fixture_openclaw()
    bad_bundle["sandbox_also_allow"] = []
    bundle_errors, _ = check_openclaw(bad_bundle)
    if not any("bundle-mcp" in err for err in bundle_errors):
        failures.append("漂移夹具没有被抓出: bundle-mcp")

    bad_h = _fixture_hermes()
    bad_h.update({
        "mcp_servers": ["rosclaw", "airtable"],
        "profiles": {"coordinator": "qwen3.5:9b"},
        "soul_global": False,
        "soul_roles": {"coordinator": True},
        "skills": {"inspect_patrol": True},
        "tick_script": False,
        "cron_text": "",
    })
    h_errors, _ = check_hermes(bad_h)
    for token in ("必须恰好 rosclaw", "缺项目角色 profile", "模型 'qwen3.5:9b'",
                  "全局 SOUL.md", "缺技能", "缺定时派单脚本", "没有 agent_loop_tick"):
        if not any(token in err for err in h_errors):
            failures.append(f"漂移夹具没有被抓出: {token}")

    if failures:
        for failure in failures:
            print(f"SELF_TEST_FAIL {failure}")
        return 1
    print("LIVE_CONFIG_SELF_TEST_OK cases=2")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="本机 Agent 活配置语义核对")
    parser.add_argument("--live", action="store_true",
                        help="采集本机 OpenClaw/Hermes；缺工具返回 3")
    parser.add_argument("--hermes-available", action="store_true",
                        help="允许 mcp.servers.hermes 处于启用状态")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not args.live:
        return _self_test()

    try:
        oc_facts = collect_openclaw()
        h_facts = collect_hermes()
    except CollectError as exc:
        print(f"LIVE_CONFIG_SKIP {exc}")
        return 3

    errors, warnings = check_openclaw(
        oc_facts, hermes_available=args.hermes_available)
    h_errors, h_warnings = check_hermes(h_facts)
    errors += h_errors
    warnings += h_warnings

    if args.json:
        print(json.dumps({"errors": errors, "warnings": warnings},
                         ensure_ascii=False, indent=2))
    for problem in errors:
        print(f"DRIFT {problem}")
    for problem in warnings:
        print(f"WARN {problem}")
    if errors:
        print(f"LIVE_CONFIG_FAILED errors={len(errors)} warnings={len(warnings)}")
        return 1
    print(f"LIVE_CONFIG_OK errors=0 warnings={len(warnings)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
