#!/usr/bin/env python3
"""Hermes/编码 Agent 的受控项目迭代入口（无 ROS 依赖）。

子命令
    audit    脱敏审计本机 Hermes/OpenClaw；不读取历史、不打印凭据、不改活配置。
    scan     读取 Git 状态并跑团队/接入只读检查，找出下一轮候选问题。
    brief    生成单目标迭代简报；只打印计划，不创建分支、不改代码。
    verify   运行固定白名单门禁，原始输出落 data/logs/evolution/。
    record   追加一条“待评审经验”；拒绝疑似密钥，不自动晋升技能。
    lessons  读取最近候选经验（默认 5 条）。

边界（config/agents/evolution_policy.yaml）
    主工作区只读；实现须在独立 worktree；合并/部署/真机运动/喷放由人负责。
    verify 的 argv 固定在 _GATE_COMMANDS，YAML 不能注入命令；不自动重试失败。
    本脚本不是常驻调度器，不调用 LLM，不升级 Hermes/OpenClaw 或系统依赖。

退出码
    0 = 检查/记录成功；1 = 审计、扫描或门禁失败；2 = 用法/配置/写入错误。
"""
import argparse
from collections import deque
from datetime import datetime, timezone
import json
import os
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import urlparse

import yaml

WS = os.environ.get(
    "INSPECT_WS",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
POLICY_PATH = os.path.join(WS, "config", "agents", "evolution_policy.yaml")
EVIDENCE_ROOT = os.path.join(WS, "data", "logs", "evolution")

# 只允许这些只读/开发门禁。gate/hil/真机回归由人按 release_flow 执行。
_GATE_COMMANDS = {
    "static": ("bash", "ci/static.sh"),
    "smoke": ("bash", "tests/smoke/run_smoke.sh"),
    "team": (sys.executable, "host/hermes_team_check.py"),
    "engineer": ("bash", "host/hermes_engineer_check.sh"),
}
_AGENT_COMMANDS = ("hermes", "openclaw", "qoder", "qoder-cn",
                   "claude", "codex", "ollama")
_SECRET_RE = re.compile(
    r"(?i)(?:api[_-]?key|token|secret|password|credential)\s*[:=]\s*\S+|"
    # 前置词边界同 secret_scan.py 的 OpenAI 形态判据（FC-46）：连字符复合词里的
    # sk- 不是 key，否则 task-dispatch 这类文档名会被判成凭据。
    r"(?:\bsk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._-]{12,})")


def _load_yaml(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _policy():
    return _load_yaml(POLICY_PATH)


def _run(argv, timeout):
    """固定 argv 执行；不经过 shell，不继承stdin，输出只用于本地证据。"""
    try:
        proc = subprocess.run(
            list(argv), cwd=WS, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors="replace", timeout=timeout, check=False)
        return {"rc": proc.returncode, "output": proc.stdout or "",
                "timed_out": False}
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", "replace")
        return {"rc": 124, "output": output + f"\nTIMEOUT {timeout}s\n",
                "timed_out": True}
    except OSError as exc:
        return {"rc": 127, "output": f"{type(exc).__name__}: {exc}\n",
                "timed_out": False}


def _trim(text, limit=5000):
    if len(text) <= limit:
        return text
    return f"... <截断 {len(text) - limit} 字符> ...\n" + text[-limit:]


def _git(*args):
    return _run(("git", *args), 30)


def _secret_like(text):
    return bool(_SECRET_RE.search(text or ""))


def _finding(level, code, message):
    return {"level": level, "code": code, "message": message}


def _local_endpoint(value):
    try:
        return (urlparse(value).hostname or "").lower() in {
            "127.0.0.1", "localhost", "::1"}
    except ValueError:
        return False


def _local_model(value, providers=None):
    """模型引用是否落在本机：显式 provider 看 baseUrl，未声明时只认 ollama/local。

    只看名字会把本机 vLLM（provider 名为 vllm-text）误判成云端；改成解析
    models.providers 的 baseUrl。声明过的 provider 即使叫 ollama 也以端点为准，
    未声明或非回环一律按远端处理。
    """
    if not isinstance(value, str) or "/" not in value:
        return False
    prefix = value.partition("/")[0]
    provider = (providers or {}).get(prefix)
    if isinstance(provider, dict):
        return _local_endpoint(provider.get("baseUrl") or "")
    return prefix in ("ollama", "local")


def audit_configs(hermes, openclaw):
    """纯函数：只返回风险代码与说明，不回显任何配置值或凭据。"""
    findings = []
    servers = hermes.get("mcp_servers") or {}
    if set(servers) != {"rosclaw"}:
        findings.append(_finding(
            "ERROR", "hermes.mcp_scope",
            "Hermes 必须只注册 rosclaw；第二条桥会绕过统一审计"))
    model = hermes.get("model") or {}
    if not _local_endpoint(model.get("base_url", "")):
        findings.append(_finding(
            "ERROR", "hermes.remote_endpoint",
            "自主迭代要求 Hermes 使用本机推理端点"))
    if int(model.get("context_length") or 0) < 65536:
        findings.append(_finding(
            "ERROR", "hermes.context_length",
            "Hermes 项目上下文必须达到 64K"))
    delegation = hermes.get("delegation") or {}
    if delegation.get("subagent_auto_approve") is True:
        findings.append(_finding(
            "ERROR", "hermes.subagent_auto_approve",
            "子 Agent 自动批准会绕过人工确认点"))
    if (hermes.get("memory") or {}).get("memory_enabled") is not True:
        findings.append(_finding(
            "WARN", "hermes.memory_disabled",
            "长期记忆未启用；候选经验只能依赖仓库证据文件"))
    terminal_cwd = (hermes.get("terminal") or {}).get("cwd")
    if terminal_cwd and os.path.realpath(terminal_cwd) != os.path.realpath(WS):
        findings.append(_finding(
            "WARN", "hermes.terminal_workspace",
            "Hermes terminal 工作目录不是本项目根目录"))

    mcp = openclaw.get("mcp") or {}
    oc_servers = mcp.get("servers") or {}
    if (oc_servers.get("hermes") or {}).get("enabled") is True:
        findings.append(_finding(
            "ERROR", "openclaw.second_hermes_bridge",
            "OpenClaw→Hermes 第二桥与项目派单契约不一致"))
    if (oc_servers.get("rosclaw") or {}).get("enabled") is not True:
        findings.append(_finding(
            "WARN", "openclaw.rosclaw_disabled",
            "rosclaw MCP 未启用；运行时快照能力不可用"))
    defaults = (openclaw.get("agents") or {}).get("defaults") or {}
    if (defaults.get("sandbox") or {}).get("mode") == "off":
        findings.append(_finding(
            "ERROR", "openclaw.sandbox_off",
            "OpenClaw 默认沙箱关闭，不适合自主修改迭代"))
    tools = openclaw.get("tools") or {}
    if (tools.get("exec") or {}).get("mode") == "full":
        findings.append(_finding(
            "ERROR", "openclaw.global_exec_full",
            "OpenClaw 全局 exec=full，自主迭代前必须按角色收紧"))

    model_specs = [("defaults", defaults.get("model") or {}),
                   ("imageModel", defaults.get("imageModel") or {})]
    providers = (openclaw.get("models") or {}).get("providers") or {}
    entries = (openclaw.get("agents") or {}).get("entries") or {}
    full_exec = []
    for agent_id, spec in entries.items():
        spec = spec or {}
        model_specs.append((f"agent:{agent_id}", spec.get("model") or {}))
        if (spec.get("tools") or {}).get("exec", {}).get("mode") == "full":
            full_exec.append(agent_id)
    if full_exec:
        findings.append(_finding(
            "WARN", "openclaw.agent_exec_full",
            "以下角色拥有任意 exec: " + ", ".join(sorted(full_exec))))
    for label, spec in model_specs:
        candidates = ([spec.get("primary")] if spec.get("primary") else [])
        candidates += list(spec.get("fallbacks") or [])
        remote = [value for value in candidates
                  if value and not _local_model(value, providers)]
        if remote:
            findings.append(_finding(
                "ERROR", "openclaw.remote_model",
                f"{label} 配置了非本地模型/fallback；项目内容可能外发"))
    channels = openclaw.get("channels") or {}
    if (channels.get("feishu") or {}).get("enabled") is True:
        findings.append(_finding(
            "WARN", "openclaw.external_channel_enabled",
            "飞书通道在线；开发迭代前需确认消息与工具权限边界"))
    if not os.path.isfile(os.path.join(WS, "AGENTS.md")):
        findings.append(_finding(
            "ERROR", "project.instructions_missing", "缺少 AGENTS.md 项目约束入口"))
    return findings


def _audit(args):
    findings = []
    hermes_path = args.hermes_config or os.path.join(
        os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes")), "config.yaml")
    openclaw_path = args.openclaw_config or os.path.join(
        os.environ.get("OPENCLAW_HOME", os.path.expanduser("~/.openclaw")), "openclaw.json")
    hermes, openclaw = {}, {}
    for label, path, loader in (("hermes", hermes_path, _load_yaml),
                                ("openclaw", openclaw_path, _load_json)):
        if not os.path.isfile(path):
            findings.append(_finding("WARN", f"{label}.config_missing",
                                     f"未找到 {label} 配置文件"))
            continue
        try:
            cfg = loader(path)
            if label == "hermes":
                hermes = cfg
            else:
                openclaw = cfg
        except (OSError, ValueError, yaml.YAMLError) as exc:
            findings.append(_finding("ERROR", f"{label}.config_parse",
                                     f"配置无法解析: {type(exc).__name__}"))
    findings.extend(audit_configs(hermes, openclaw))
    commands = {name: bool(shutil.which(name)) for name in _AGENT_COMMANDS}
    errors = sum(item["level"] == "ERROR" for item in findings)
    warnings = sum(item["level"] == "WARN" for item in findings)
    if args.json:
        print(json.dumps({"errors": errors, "warnings": warnings,
                          "commands": commands, "findings": findings},
                         ensure_ascii=False, indent=2))
    else:
        for item in findings:
            print(f"[{item['level']}] {item['code']}: {item['message']}")
        print("commands: " + " ".join(
            f"{name}={'yes' if ok else 'no'}" for name, ok in commands.items()))
        print(f"AGENT_AUDIT_{'FAIL' if errors else 'OK'} "
              f"errors={errors} warnings={warnings}")
    return 1 if errors else 0


def _project_scan(policy):
    head = _git("rev-parse", "HEAD")
    status = _git("status", "--short")
    diff = _git("diff", "--stat")
    checks = {}
    timeouts = policy.get("timeouts_sec") or {}
    for gate in ("team", "engineer"):
        result = _run(_GATE_COMMANDS[gate], int(timeouts.get(gate) or 120))
        checks[gate] = {"rc": result["rc"], "output": _trim(result["output"])}
    dirty_files = [line for line in (status["output"] or "").splitlines() if line]
    return {
        "base_commit": (head["output"] or "").strip() or "unknown",
        "dirty": bool(dirty_files),
        "dirty_files": dirty_files,
        "diff_stat": (diff["output"] or "").strip(),
        "checks": checks,
        "ready": all(item["rc"] == 0 for item in checks.values()),
    }


def _scan(args):
    report = _project_scan(_policy())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ready"] else 1


def render_brief(objective, policy, scan):
    """生成可直接交给编码 Agent 的单回合简报（纯文本，无执行副作用）。"""
    budget = policy["change_budget"]
    workspace = policy["workspace"]
    evidence = policy["evidence"]
    lines = [
        "# Agent 单回合迭代简报",
        "",
        f"- objective: {objective}",
        f"- base_commit: {scan['base_commit']}",
        f"- main_checkout: {workspace['main_checkout']}（dirty={scan['dirty']}，"
        f"现有改动 {len(scan['dirty_files'])} 项，先识别归属）",
        f"- project_ready: {scan['ready']}",
        "",
        "## 检查基线",
    ]
    for name, result in scan["checks"].items():
        lines.append(f"- {name}: rc={result['rc']}（失败保留原输出，不得隐藏）")
    lines += [
        "",
        "## 本轮约束",
        f"- 仅在独立 {workspace['implementation']} 实现；主工作区不直接修改。",
        f"- 最多 {budget['max_objectives']} 个目标、{budget['max_files']} 个文件、"
        f"{budget['max_iterations']} 次实现—验证回合。",
        f"- 同一失败指纹第二次出现即停；最多 {budget['max_failed_verifications']} 次失败验证。",
        "- protected 路径须先取得人工批准；禁止自动合并、推送、部署、真机运动与喷放。",
        "- 禁止安装/升级依赖、修改本机 Agent 活配置、上传仓库或配置到外部服务。",
        "",
        "## 验收与证据",
        "- 默认门禁: " + ", ".join(policy["gates"]["default"]),
        "- 必留: " + ", ".join(evidence["required"]),
        f"- 原始日志: {evidence['root']}",
        "- reviewer PASS 后由人合并；经验只记为 pending_reviewer_and_human。",
        "",
        "## 交付格式",
        "changed_files / diff 摘要 / 原始门禁结果 / 未解决风险 / rollback / 待评审经验。",
    ]
    return "\n".join(lines) + "\n"


def _brief(args):
    if not 8 <= len(args.objective.strip()) <= 500 or _secret_like(args.objective):
        print("ERROR: objective 长度须为 8~500 且不得包含疑似凭据", file=sys.stderr)
        return 2
    policy = _policy()
    print(render_brief(args.objective.strip(), policy, _project_scan(policy)))
    return 0


def _runtime_path(relative):
    root = os.path.realpath(WS)
    logs = os.path.join(root, "data", "logs")
    path = os.path.realpath(os.path.join(root, relative))
    if not path.startswith(logs + os.sep):
        raise ValueError(f"运行期证据必须位于 data/logs/ 下: {relative}")
    return path


def _verify(args):
    policy = _policy()
    allowed = set(policy["gates"]["allowed"])
    unknown = [gate for gate in args.gates if gate not in allowed]
    if unknown:
        print(f"ERROR: 非白名单门禁 {unknown}; allowed={sorted(allowed)}", file=sys.stderr)
        return 2
    evidence_root = _runtime_path(policy["evidence"]["root"])
    os.makedirs(evidence_root, exist_ok=True)
    for gate in args.gates:
        timeout = min(int(policy["timeouts_sec"].get(gate) or 120),
                      int(policy["change_budget"]["max_command_seconds"]))
        result = _run(_GATE_COMMANDS[gate], timeout)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        path = os.path.join(evidence_root, f"{stamp}_{os.getpid()}_{gate}.log")
        text = (f"gate={gate}\nargv={list(_GATE_COMMANDS[gate])}\n"
                f"timeout={timeout}\nrc={result['rc']}\n\n{result['output']}")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if result["output"]:
            print(_trim(result["output"], 4000))
        if result["rc"] == 0:
            print(f"EVOLUTION_VERIFY_OK gate={gate} log={os.path.relpath(path, WS)}")
        else:
            print(f"EVOLUTION_VERIFY_FAIL gate={gate} rc={result['rc']} "
                  f"log={os.path.relpath(path, WS)}")
            return 1
    return 0


def _record(args):
    values = [args.objective, args.lesson] + list(args.evidence or [])
    if any(_secret_like(value) for value in values):
        print("ERROR: 经验与证据不得包含疑似凭据", file=sys.stderr)
        return 2
    if not args.objective.strip() or not args.lesson.strip():
        print("ERROR: objective/lesson 不能为空", file=sys.stderr)
        return 2
    if len(args.lesson) > 4000:
        print("ERROR: lesson 超过 4000 字符；请先提炼成一条经验", file=sys.stderr)
        return 2
    policy = _policy()
    if policy["memory"].get("store_secrets") is not False:
        print("ERROR: 策略必须显式 store_secrets: false", file=sys.stderr)
        return 2
    path = _runtime_path(policy["memory"]["path"])
    head = _git("rev-parse", "HEAD")
    evidence = [os.path.relpath(_runtime_path(item), WS)
                for item in (args.evidence or [])]
    record = {
        "schema_version": 1,
        "ts": datetime.now(timezone.utc).isoformat(),
        "base_commit": (head["output"] or "").strip() or "unknown",
        "objective": args.objective.strip(),
        "result": args.result,
        "lesson": args.lesson.strip(),
        "evidence": evidence,
        "promotion": "pending_reviewer_and_human",
    }
    sys.path.insert(0, os.path.join(WS, "src", "insp_common"))
    from insp_common.jsonl import append_jsonl  # noqa: E402
    if not append_jsonl(path, record):
        print("ERROR: 经验写入失败；未阻断项目业务，也未假装成功", file=sys.stderr)
        return 2
    print(f"EVOLUTION_RECORD_OK path={os.path.relpath(path, WS)} "
          "promotion=pending_reviewer_and_human")
    return 0


def _lessons(args):
    policy = _policy()
    path = _runtime_path(policy["memory"]["path"])
    if not os.path.isfile(path):
        print("[]")
        return 0
    with open(path, encoding="utf-8") as fh:
        lines = deque(fh, maxlen=args.limit)
    records = []
    for line in lines:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            records.append({"error": "invalid_jsonl_record"})
    print(json.dumps(records, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    audit = sub.add_parser("audit", help="脱敏审计本机 Agent 配置")
    audit.add_argument("--hermes-config")
    audit.add_argument("--openclaw-config")
    audit.add_argument("--json", action="store_true")
    audit.set_defaults(func=_audit)

    scan = sub.add_parser("scan", help="扫描项目状态与只读验收")
    scan.set_defaults(func=_scan)

    brief = sub.add_parser("brief", help="生成单目标迭代简报")
    brief.add_argument("--objective", required=True)
    brief.set_defaults(func=_brief)

    verify = sub.add_parser("verify", help="运行固定门禁并保存原始日志")
    verify.add_argument("gates", nargs="+", choices=sorted(_GATE_COMMANDS))
    verify.set_defaults(func=_verify)

    record = sub.add_parser("record", help="记录待评审经验")
    record.add_argument("--objective", required=True)
    record.add_argument("--result", required=True,
                        choices=("completed", "failed", "abandoned"))
    record.add_argument("--lesson", required=True)
    record.add_argument("--evidence", action="append", default=[])
    record.set_defaults(func=_record)

    lessons = sub.add_parser("lessons", help="读取最近候选经验")
    lessons.add_argument("--limit", type=int, default=5, choices=range(1, 21),
                         metavar="1..20")
    lessons.set_defaults(func=_lessons)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (OSError, ValueError, KeyError, yaml.YAMLError) as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
