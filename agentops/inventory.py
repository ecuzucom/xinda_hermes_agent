"""本机 Agent 清单校验 + 漂移检测（只读）。

它回答三个问题
    1. 登记表里的每个 agent 的 `source_of_truth` 是否真实存在（幽灵条目）；
    2. 模板里的 MCP server 与登记表是否一致（有人偷偷加了第三个 server）；
       下游专属的模板（`config/openclaw.json.example`、`host/hermes_config.host.yaml`）
       在本仓不存在 → 只出 `WARN`，那意味着"这台机器没接那条战线"，不是漂移；
    3. 输出里绝不能出现密钥（只按白名单字段取数，并对结果再做一次模式拦截）。

安全
    * 只读仓库文件与（可选的）`~/.hermes/config.yaml`，不启动任何进程；
    * 家目录配置只取 `model.default` / `mcp_servers` 键名 / `approvals.mode`，
      其余字段一律不落到输出里；
    * 输出 JSON 里出现 `token|secret|password|api_key` 形态的值 → 直接失败。

退出码: 0 = INVENTORY_OK / 1 = 漂移或缺失 / 3 = 读不到登记表
"""
import argparse
import json
import os
import re
import sys

from agentops import paths

REGISTRY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "registry.yaml")
SCHEMA = os.path.join(paths.WS, "agentops", "schemas", "registry.json")
SECRET = re.compile(
    r"(?i)(token|secret|password|api[_-]?key)\b[\"']?\s*[:=]\s*[\"']?[^\s,}]+")


def load(path=None):
    """读登记表：现场 `registry.yaml` 优先，缺失时回退入库模板（`HC-09`）。"""
    data = paths.load_yaml_with_example(path or REGISTRY, "REGISTRY")
    with open(SCHEMA, encoding="utf-8") as fh:
        schema = json.load(fh)
    paths.validate(data, schema, "registry")
    return data


def _openclaw_servers():
    """下游仓才有的 OpenClaw 模板；本仓缺它不是漂移，是「这台机器没接那条战线」。"""
    path = os.path.join(paths.WS, "config", "openclaw.json.example")
    if not os.path.exists(path):
        return set(), [f"未接下游: 缺 OpenClaw 模板 {paths.rel(path)}（MCP 一致性未校验）"]
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    servers = set(((data.get("mcp") or {}).get("servers") or {}))
    return servers, []


def _hermes_servers():
    path = os.path.join(paths.WS, "host", "hermes_config.host.yaml")
    if not os.path.exists(path):
        return set(), [f"未接下游: 缺 Hermes 模板 {paths.rel(path)}（MCP 一致性未校验）"]
    data = paths.load_yaml(path)
    return set(data.get("mcp_servers") or {}), []


def _live_hermes():
    """可选：读本机 ~/.hermes/config.yaml 的**白名单字段**（不存在就跳过）。"""
    path = os.path.expanduser("~/.hermes/config.yaml")
    if not os.path.exists(path):
        return None
    try:
        data = paths.load_yaml(path)
    except Exception as exc:  # noqa: BLE001 - 家目录配置坏了不该让清单失败
        return {"error": f"{type(exc).__name__}: {exc}"}
    model = (data.get("model") or {}).get("default", "")
    approvals = (data.get("approvals") or {}).get("mode", "")
    return {
        "model_default": str(model),
        "mcp_servers": sorted((data.get("mcp_servers") or {})),
        "approvals_mode": str(approvals),
    }


def collect(registry=None):
    registry = registry or load()
    problems = []
    notices = []
    ids = [a["id"] for a in registry["agents"]]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        problems.append(f"agent id 重复: {dup}")
    for agent in registry["agents"]:
        source = agent["source_of_truth"]
        if not os.path.exists(os.path.join(paths.WS, source)):
            problems.append(f"{agent['id']}: source_of_truth 不存在 -> {source}")
        if agent["ros_access"] == "full" and "rosclaw" not in agent["mcp_servers"]:
            problems.append(f"{agent['id']}: ros_access=full 却没有 rosclaw server")

    oc_servers, oc_notices = _openclaw_servers()
    notices += oc_notices
    hermes_servers, h_notices = _hermes_servers()
    notices += h_notices
    if hermes_servers and hermes_servers != {"rosclaw"}:
        problems.append(
            f"Hermes 模板 mcp_servers 必须恰好 rosclaw，实得 {sorted(hermes_servers)}")
    for agent in registry["agents"]:
        if agent["id"] == "openclaw" and oc_servers:
            drift = set(agent["mcp_servers"]) ^ oc_servers
            if drift:
                problems.append(f"openclaw 清单与模板漂移: {sorted(drift)}")
        if agent["id"] == "hermes" and hermes_servers:
            drift = set(agent["mcp_servers"]) ^ hermes_servers
            if drift:
                problems.append(f"hermes 清单与模板漂移: {sorted(drift)}")

    snapshot = {
        "agents": [{
            "id": a["id"],
            "kind": a["kind"],
            "runtime": a["runtime"],
            "ros_access": a["ros_access"],
            "mcp_servers": list(a["mcp_servers"]),
            "risk": a["risk"],
            "owner": a["owner"],
            "source_of_truth": a["source_of_truth"],
            "known_gaps": list(a["known_gaps"]),
        } for a in registry["agents"]],
        "openclaw_mcp_servers": sorted(oc_servers),
        "hermes_mcp_servers": sorted(hermes_servers),
        "live_hermes": _live_hermes(),
        "notices": notices,
        "drift": problems,
    }
    return snapshot, problems


def _assert_no_secrets(payload):
    blob = json.dumps(payload, ensure_ascii=False)
    found = SECRET.findall(blob)
    if found:
        raise ValueError(f"清单输出疑似包含密钥字段: {sorted(set(found))}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="本机 Agent 清单校验")
    parser.add_argument("--out", default=os.path.join(paths.TEAM_DIR,
                                                      "agent_inventory.json"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        snapshot, problems = collect()
        _assert_no_secrets(snapshot)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"INVENTORY_ERROR: {exc}", file=sys.stderr)
        return 3

    paths.write_json(args.out, snapshot)
    if args.json:
        print(json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True))
    for notice in snapshot["notices"]:
        print(f"WARN {notice}")
    for problem in problems:
        print(f"DRIFT {problem}")
    if problems:
        print(f"INVENTORY_FAILED agents={len(snapshot['agents'])} "
              f"drift={len(problems)}")
        return 1
    print(f"INVENTORY_OK agents={len(snapshot['agents'])} drift=0 "
          f"out={paths.rel(args.out)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
