"""Agent 运行时自升级：npm 全局包（hermes-agent / openclaw）的分级升级通道。

流程（全自动，带 staging 与回滚）：
    1. npm view 查最新版本，与已装版本比对；
    2. 先装进隔离前缀 state/selfupdate/staging（不碰全局），跑冒烟命令；
    3. 冒烟绿 → npm install -g 升级 → 全局冒烟 + 健康检查；
    4. 任何一步红 → 回装旧版本（npm install -g pkg@prev）并记录。
历史进 state/selfupdate/history.jsonl，周报聚合。

边界：只升级 selfupdate.yaml 登记的包；模型权重/容器镜像不在此通道（human 级）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from agentops_hub import util


def load_config() -> dict:
    return util.load_yaml(util.p("selfupdate.yaml"))


def history_path() -> str:
    return os.path.join(util.STATE, "selfupdate", "history.jsonl")


def record(entry: dict):
    entry["ts"] = round(time.time(), 3)
    util.append_jsonl(history_path(), entry)


def installed_versions() -> dict:
    res = util.run_cmd(["npm", "ls", "-g", "--depth=0", "--json"], timeout=120)
    try:
        data = json.loads(res["stdout"] or "{}")
        return {k: v.get("version", "")
                for k, v in (data.get("dependencies") or {}).items()}
    except ValueError:
        return {}


def latest_version(package: str) -> str:
    res = util.run_cmd(["npm", "view", package, "version"], timeout=120)
    return res["stdout"].strip() if res["exit"] == 0 else ""


def _smoke(cmds: list, cwd: str | None = None) -> list:
    return [util.run_cmd(c, cwd=cwd, timeout=180) for c in cmds]


def _all_ok(results: list) -> bool:
    return all(r["exit"] == 0 for r in results)


def upgrade_tool(tool: dict, current: str, dry_run: bool = False) -> dict:
    pkg = tool["package"]
    latest = latest_version(pkg)
    entry = {"tool": tool["name"], "package": pkg,
             "from": current, "to": latest, "status": "unknown"}
    if not latest:
        entry["status"] = "check_failed"
        record(entry)
        return entry
    if latest == current:
        entry["status"] = "up_to_date"
        record(entry)
        return entry
    if dry_run:
        entry["status"] = "update_available(dry-run)"
        record(entry)
        return entry

    # 1) staging 隔离安装 + 冒烟
    staging = os.path.join(util.STATE, "selfupdate", "staging",
                           f"{pkg}-{latest}")
    os.makedirs(staging, exist_ok=True)
    res = util.run_cmd(["npm", "install", "--prefix", staging,
                        f"{pkg}@{latest}"], timeout=900)
    if res["exit"] != 0:
        entry["status"] = "staging_install_failed"
        entry["note"] = res["stderr"][-400:]
        record(entry)
        return entry
    bin_dir = os.path.join(staging, "node_modules", ".bin")
    smoke_cmds = [c.replace("{bin_dir}", bin_dir)
                  for c in tool.get("smoke", ["{bin_dir}/" + tool["bin"] + " --version"])]
    staging_smoke = _smoke(smoke_cmds)
    if not _all_ok(staging_smoke):
        entry["status"] = "staging_smoke_failed"
        entry["note"] = "; ".join(r["stderr"][-200:] for r in staging_smoke
                                  if r["exit"] != 0)
        record(entry)
        return entry

    # 2) 全局升级 + 冒烟 + 健康检查
    res = util.run_cmd(["npm", "install", "-g", f"{pkg}@{latest}"], timeout=900)
    if res["exit"] != 0:
        entry["status"] = "global_install_failed"
        entry["note"] = res["stderr"][-400:]
        record(entry)
        return entry
    global_smoke = _smoke(tool.get("smoke_global",
                                   [tool["bin"] + " --version"]))
    health = _smoke(tool.get("health", []))
    if _all_ok(global_smoke) and _all_ok(health):
        entry["status"] = "upgraded"
        record(entry)
        return entry

    # 3) 回滚到旧版本
    back = util.run_cmd(["npm", "install", "-g", f"{pkg}@{current}"],
                        timeout=900)
    entry["status"] = ("rolled_back" if back["exit"] == 0
                       else "rollback_failed")
    entry["note"] = "; ".join(r["stderr"][-200:]
                              for r in global_smoke + health if r["exit"] != 0)
    record(entry)
    return entry


def main(argv=None):
    parser = argparse.ArgumentParser(description="agentops_hub 运行时自升级")
    parser.add_argument("--dry-run", action="store_true",
                        help="只检查版本差异，不安装")
    parser.add_argument("--tool", help="只升级指定工具（默认全部）")
    args = parser.parse_args(argv)
    cfg = load_config()
    installed = installed_versions()
    results = []
    for tool in cfg["tools"]:
        if args.tool and tool["name"] != args.tool:
            continue
        current = installed.get(tool["package"], "")
        results.append(upgrade_tool(tool, current, dry_run=args.dry_run))
        print(json.dumps(results[-1], ensure_ascii=False))
    bad = [r for r in results if r["status"] in
           ("check_failed", "staging_install_failed", "staging_smoke_failed",
            "global_install_failed", "rollback_failed")]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())