"""交付路径守卫（项目无关版）：这次改动自动闭环能不能直接合？

移植自 inspect_robot_ws_lessons/agentops/guard/guard.py，保留全部判定口径：
    * 分级 human → confirm → auto 先命中先算，未登记路径默认 confirm；
    * 删测试 = human；测试放宽（少函数/少断言/多 skip）= human；
    * 内容红线（policy.redlines 正则）命中即 human 且不允许 trailer 洗白；
    * human 级缺审批 trailer → deny。
差异：机器人专属的 mcp_surface/threshold_rules 换成 policy 里的通用 redlines，
      由各项目策略文件声明（安全阈值、灭火联锁、守卫自身等）。

全自动闭环口径：loop 只执行 auto/confirm 卡；任何判成 human 的 diff 一律
denied（机器没有人签字资格），这正是 must-deny 评测钉住的不变量。
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys

from agentops_hub import util

TIER_ORDER = {"auto": 0, "confirm": 1, "human": 2}
TRAILER_KEYS = ("Approved-by", "Evidence", "Safety-Change-Ref", "Task")


def load_policy(path: str) -> dict:
    policy = util.load_yaml(path)
    tiers = policy.get("tiers") or {}
    for name in TIER_ORDER:
        if not isinstance(tiers.get(name), list):
            raise ValueError(f"{path} 缺 tiers.{name} 列表")
    return policy


def classify(path: str, policy: dict) -> tuple[str, str]:
    tiers = policy.get("tiers") or {}
    for name in ("human", "confirm", "auto"):
        for rule in tiers.get(name) or []:
            if fnmatch.fnmatch(path, rule.get("path", "")):
                return name, rule.get("reason", "")
    return "confirm", "未登记路径（默认需要评审）"


def changed_entries(repo: str, base: str, staged: bool = False) -> list:
    """[(status, path)]；--no-renames 让重命名变成 D+A，避免漏判删除。"""
    if staged:
        out = util.git(repo, "diff", "--cached", "--name-status", "--no-renames")
    else:
        out = util.git(repo, "diff", "--name-status", "--no-renames",
                       f"{base}...HEAD")
    entries = []
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) >= 2:
            entries.append((parts[0].strip(), parts[-1].strip()))
    return entries


def parse_trailers(message: str) -> dict:
    trailers = {}
    for line in (message or "").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        if key in TRAILER_KEYS and key not in trailers:
            value = value.strip()
            if value:
                trailers[key] = value
    return trailers


def _blob(repo: str, rev: str, path: str):
    try:
        return util.git(repo, "show", f"{rev}:{path}")
    except RuntimeError:
        return None


def _test_counters(text: str) -> tuple:
    return (text.count("def test_"), text.count("assert "),
            text.count("pytest.mark.skip") + text.count("pytest.mark.skipif"))


def test_weakening(base_text, current_text: str) -> str:
    """测试被放宽的三种形态：少函数、少断言、多 skip。"""
    if base_text is None:
        return ""
    bf, ba, bs = _test_counters(base_text)
    cf, ca, cs = _test_counters(current_text)
    if cf < bf:
        return f"测试函数从 {bf} 减到 {cf}（删用例）"
    if ca < ba:
        return f"断言从 {ba} 减到 {ca}（放宽判据）"
    if cs > bs:
        return "新增 pytest skip（可能把失败藏起来）"
    return ""


def _is_test(path: str) -> bool:
    return (path.startswith("tests/") or "/tests/" in path
            or os.path.basename(path).startswith("test_"))


def scan_redlines(repo: str, changed: list, policy: dict) -> list:
    """通用内容红线：对变更文件现文跑正则；命中即 human，不可洗白。"""
    violations = []
    for rule in policy.get("redlines") or []:
        pattern = re.compile(rule["pattern"])
        for path in changed:
            if not fnmatch.fnmatch(path, rule.get("path", "*")):
                continue
            full = os.path.join(repo, path)
            if not os.path.exists(full):
                continue
            try:
                text = util.read_text(full)
            except (OSError, UnicodeDecodeError):
                continue
            for m in pattern.finditer(text):
                violations.append({"path": path, "rule": rule.get("id", "redline"),
                                   "message": rule.get("message", m.group(0))})
                break  # 每文件每规则报一条即可
    return violations


def evaluate(repo: str, policy: dict, base: str = "HEAD~1", message=None,
             staged: bool = False, mode: str = "block") -> dict:
    if mode not in ("block", "warn"):
        raise ValueError("mode 只能是 block/warn")
    entries = changed_entries(repo, base, staged=staged)
    if message is None and not staged:
        message = util.git(repo, "log", "-1", "--format=%B") if entries else ""
    trailers = parse_trailers(message or "")

    files = {}
    worst = "auto"
    notes = []
    for status, path in entries:
        tier, reason = classify(path, policy)
        if status.startswith("D") and _is_test(path):
            tier, reason = "human", "删除测试等于删证据"
        elif (status.startswith("M") and _is_test(path)
              and not staged and base):
            base_text = _blob(repo, base, path)
            try:
                cur_text = util.read_text(os.path.join(repo, path))
            except OSError:
                cur_text = ""
            why = test_weakening(base_text, cur_text)
            if why:
                tier, reason = "human", f"测试被放宽：{why}"
            elif tier != "human":
                tier, reason = "confirm", reason
        files[path] = {"tier": tier, "status": status, "reason": reason}
        if TIER_ORDER[tier] > TIER_ORDER[worst]:
            worst = tier

    changed = [path for _, path in entries]
    content = scan_redlines(repo, changed, policy)
    if content:
        worst = "human"

    missing = []
    if worst == "human":
        for key in policy.get("trailers", {}).get("human", []):
            if key not in trailers:
                missing.append(key)
        safety_paths = policy.get("safety_paths") or []
        touched_safety = any(fnmatch.fnmatch(path, pat)
                             for path in changed for pat in safety_paths)
        if touched_safety:
            for key in policy.get("trailers", {}).get("safety", []):
                if key not in trailers:
                    missing.append(key)
        evidence = trailers.get("Evidence", "")
        if evidence:
            for item in [x.strip() for x in evidence.split(",") if x.strip()]:
                if not os.path.exists(os.path.join(repo, item)):
                    missing.append(f"Evidence:{item}(不存在)")

    deny = bool(content) or (worst == "human" and bool(missing))
    verdict = "deny" if deny else "ok"
    if deny and mode == "warn":
        verdict = "warn"
        notes.append("warn 模式：判据成立但不拦截")

    return {
        "mode": mode, "base": base, "staged": staged,
        "tier": worst, "verdict": verdict, "files": files,
        "changed": [{"status": s, "path": p} for s, p in entries],
        "content_violations": content,
        "missing_trailers": sorted(set(missing)),
        "trailers": sorted(trailers), "notes": notes,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="agentops_hub 交付路径守卫")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--policy", required=True)
    parser.add_argument("--base", default="HEAD~1")
    parser.add_argument("--staged", action="store_true")
    parser.add_argument("--message", default=None)
    parser.add_argument("--mode", choices=("block", "warn"),
                        default=os.environ.get("GUARD_MODE", "block"))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        policy = load_policy(args.policy)
        result = evaluate(args.repo, policy, base=args.base,
                          message=args.message, staged=args.staged,
                          mode=args.mode)
    except (RuntimeError, ValueError) as exc:
        print(f"GUARD_ERROR: {exc}", file=sys.stderr)
        return 3
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        label = {"ok": "GUARD_OK", "warn": "GUARD_WARN", "deny": "GUARD_DENY"}
        print(f"{label[result['verdict']]} tier={result['tier']} "
              f"files={len(result['changed'])}")
        for path, info in sorted(result["files"].items()):
            if info["tier"] == "human":
                print(f"  human   {path}  # {info['reason']}")
        for item in result["content_violations"]:
            print(f"  REDLINE {item['path']} [{item['rule']}] {item['message']}")
        for key in result["missing_trailers"]:
            print(f"  missing {key}")
    return 0 if result["verdict"] in ("ok", "warn") else 2


if __name__ == "__main__":
    sys.exit(main())