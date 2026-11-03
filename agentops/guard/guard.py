"""交付路径守卫：这次改动需要谁签字？（**不是**安全判定）

一句话
    读 `git diff` 的文件清单 + commit message 里的审批锚点，回答
    “能不能直接合”。它不读阈值、不发速度、不判火情 —— 运行时安全判定仍然只在
    `src/rosclaw/src/safety_validator.cpp`。

为什么需要
    `config/agents/team.yaml` 的 `mcp_tools` / `write_scope` 是**治理约束**，
    `doc/09 §11.1` 自己就写了“它不是运行时 ACL”。只要没人执行，Agent（或人）
    改安全阈值、删用例、把 HIL 期限放宽，都只需要一句“跑绿了”。

审批锚点（git commit trailer，三处可复算：hook / CI / git log）
    Approved-by:        现场或交付负责人（不是 Agent 自称）
    Evidence:           逗号分隔的仓内证据路径（必须真实存在）
    Safety-Change-Ref:  改安全面时必须含 `doc/00` 与 `§2`

退出码
    0 = 放行（或 warn 模式下的“放行但记录”）
    2 = 拒绝
    3 = 用法/环境错误（不是 diff 的问题）

灰度
    `GUARD_MODE=warn`：判据照判，但不拦。计划先用一周收集误伤，再切 block。
    hook 永远用 warn（提交时还没有 message，拿不到 trailer）；CI 用 block。
"""
import argparse
import fnmatch
import json
import os
import subprocess
import sys

from agentops import paths
from agentops.checks import mcp_surface, threshold_rules

HERE = os.path.dirname(os.path.abspath(__file__))
POLICY_PATH = os.path.join(HERE, "paths.yaml")

TIER_ORDER = {"auto": 0, "confirm": 1, "human": 2}
TRAILER_KEYS = ("Approved-by", "Evidence", "Safety-Change-Ref")
OPENCLAW = "config/openclaw.json.example"
HERMES = "host/hermes_config.host.yaml"


def load_policy(path=POLICY_PATH):
    if not os.path.exists(path):
        fallback = path.replace("paths.yaml", "paths.example.yaml")
        if not os.path.exists(fallback):
            raise FileNotFoundError(
                f"守卫策略缺失：{path}（复制 paths.example.yaml 起步）")
        print(f"GUARD_POLICY_FALLBACK: 使用模板 {fallback}"
              "（评审用夹具，投产前请落 paths.yaml）", file=sys.stderr)
        path = fallback
    policy = paths.load_yaml(path)
    tiers = policy.get("tiers") or {}
    for name in TIER_ORDER:
        if not isinstance(tiers.get(name), list):
            raise ValueError(f"guard/paths.yaml 缺 tiers.{name} 列表")
    # 单源：受控迭代策略里的 protected 路径也是 human 级。两份清单各写一份就会漂——
    # 策略说“要人工批准”，守卫却说“只需评审”，等于策略作废。
    for item in _evolution_protected():
        rule = {"path": item, "reason": "evolution_policy.write_scope.protected"}
        if not any(existing.get("path") == item
                   for existing in tiers["human"]):
            tiers["human"].append(rule)
    return policy


def _evolution_protected():
    """从 config/agents/evolution_policy.yaml 读受保护路径（缺文件就空）。"""
    path = os.path.join(paths.WS, "config", "agents", "evolution_policy.yaml")
    if not os.path.exists(path):
        return []
    data = paths.load_yaml(path)
    scope = data.get("write_scope") or {}
    protected = scope.get("protected") or []
    return [item for item in protected if isinstance(item, str) and item]


def _match(path, pattern):
    """按 fnmatch 匹配；`*` 在本仓口径下允许跨目录（与 Makefile 直觉一致）。"""
    return fnmatch.fnmatch(path, pattern)


def classify(path, policy):
    """返回 (tier, reason)；未命中任何规则按 confirm（宁可多一次评审）。"""
    tiers = policy.get("tiers") or {}
    for name in ("human", "confirm", "auto"):
        for rule in tiers.get(name) or []:
            if _match(path, rule.get("path", "")):
                return name, rule.get("reason", "")
    return "confirm", "未登记路径（默认需要评审）"


def _git(repo, *args):
    proc = subprocess.run(["git", "-C", repo, *args],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败: {proc.stderr.strip()}")
    return proc.stdout


def changed_entries(repo, base, staged=False):
    """[(status, path)]；`--no-renames` 让重命名变成 D+A，避免漏判删除。"""
    if staged:
        out = _git(repo, "diff", "--cached", "--name-status", "--no-renames")
    else:
        out = _git(repo, "diff", "--name-status", "--no-renames", f"{base}...HEAD")
    entries = []
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) >= 2:
            entries.append((parts[0].strip(), parts[-1].strip()))
    return entries


def parse_trailers(message):
    """解析 commit message 尾部 trailer；同名取第一条非空值。"""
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


def _blob(repo, rev, path):
    """取某个版本的文件文本；不存在返回 None（新增/删除都靠这个分支）。"""
    try:
        return _git(repo, "show", f"{rev}:{path}")
    except RuntimeError:
        return None


def _test_counters(text):
    return (text.count("def test_"), text.count("assert "),
            text.count("pytest.mark.skip") + text.count("pytest.mark.skipif"))


def test_weakening(base_text, current_text):
    """测试被放宽的三种形态：少函数、少断言、多 skip。"""
    if base_text is None:
        return ""
    base_funcs, base_asserts, base_skips = _test_counters(base_text)
    cur_funcs, cur_asserts, cur_skips = _test_counters(current_text)
    if cur_funcs < base_funcs:
        return f"测试函数从 {base_funcs} 减到 {cur_funcs}（删用例）"
    if cur_asserts < base_asserts:
        return f"断言从 {base_asserts} 减到 {cur_asserts}（放宽判据）"
    if cur_skips > base_skips:
        return "新增 pytest skip（可能把失败藏起来）"
    return ""


def evaluate(repo, policy, base="HEAD~1", message=None, staged=False,
             mode="block"):
    """核心判定：返回结构化结果（CLI 与评测集共用同一路径）。"""
    if mode not in ("block", "warn"):
        raise ValueError("mode 只能是 block/warn")
    entries = changed_entries(repo, base, staged=staged)
    if message is None and not staged:
        message = _git(repo, "log", "-1", "--format=%B") if entries else ""
    trailers = parse_trailers(message or "")

    files = {}
    worst = "auto"
    content = []
    notes = []
    for status, path in entries:
        tier, reason = classify(path, policy)
        if status.startswith("D") and path.startswith("tests/"):
            tier, reason = "human", "删除测试等于删证据"
        elif (status.startswith("M") and path.startswith("tests/")
              and not staged and base):
            base_text = _blob(repo, base, path)
            try:
                cur_text = paths.read_text(os.path.join(repo, path))
            except OSError:
                cur_text = ""
            why = test_weakening(base_text, cur_text)
            if why:
                tier, reason = "human", f"测试被放宽：{why}"
            elif tier != "human":
                # 只把“普通测试改动”降到 confirm；tests/hil/** 这类人审路径
                # 不能因为“只是改了一行”就降级。
                tier, reason = "confirm", reason
        files[path] = {"tier": tier, "status": status, "reason": reason}
        if TIER_ORDER[tier] > TIER_ORDER[worst]:
            worst = tier

    # 内容红线：命中即 human 且不允许用 trailer 洗白（这是“写法本身越权”）
    changed = [path for _, path in entries]
    if OPENCLAW in changed:
        for problem in mcp_surface.check_openclaw(os.path.join(repo, OPENCLAW)):
            content.append({"path": OPENCLAW, "rule": "mcp-surface",
                            "message": problem})
    if HERMES in changed:
        for problem in mcp_surface.check_hermes(os.path.join(repo, HERMES)):
            content.append({"path": HERMES, "rule": "mcp-surface",
                            "message": problem})
    changed_py = [path for path in changed
                  if path.endswith(".py") and path.startswith("src/")]
    for path, rule, message_text in threshold_rules.scan_changed(
            changed_py, lambda rel: paths.read_text(os.path.join(repo, rel))):
        content.append({"path": path, "rule": rule, "message": message_text})
    if content:
        worst = "human"

    missing = []
    if worst == "human":
        for key in policy.get("trailers", {}).get("human", []):
            if key not in trailers:
                missing.append(key)
        safety_paths = policy.get("safety_paths") or []
        touched_safety = any(_match(path, pat)
                             for path in changed for pat in safety_paths)
        if touched_safety:
            for key in policy.get("trailers", {}).get("safety", []):
                if key not in trailers:
                    missing.append(key)
            ref = trailers.get("Safety-Change-Ref", "")
            if ref and ("doc/00" not in ref or "§2" not in ref):
                missing.append("Safety-Change-Ref(doc/00 §2)")
        evidence = trailers.get("Evidence", "")
        if evidence:
            for item in [x.strip() for x in evidence.split(",") if x.strip()]:
                if not os.path.exists(os.path.join(repo, item)):
                    missing.append(f"Evidence:{item}(不存在)")

    deny = bool(content) or (worst == "human" and bool(missing))
    verdict = "deny" if deny else ("warn" if content or (worst == "human" and missing) else "ok")
    if deny and mode == "warn":
        verdict = "warn"
        notes.append("warn 模式：判据成立但不拦截（先收集误伤，再切 block）")

    return {
        "mode": mode,
        "base": base,
        "staged": staged,
        "tier": worst,
        "verdict": verdict,
        "files": files,
        "changed": [{"status": s, "path": p} for s, p in entries],
        "content_violations": content,
        "missing_trailers": sorted(set(missing)),
        "trailers": sorted(trailers),
        "notes": notes,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent 交付路径守卫")
    parser.add_argument("--repo", default=paths.WS, help="仓库根（默认本仓）")
    parser.add_argument("--base", default="origin/master", help="对比基线")
    parser.add_argument("--staged", action="store_true", help="只看暂存区（pre-commit）")
    parser.add_argument("--message", default=None, help="待评审的 commit message")
    parser.add_argument("--mode", choices=("block", "warn"),
                        default=os.environ.get("GUARD_MODE", "block"))
    parser.add_argument("--json", action="store_true", help="打印完整 JSON")
    args = parser.parse_args(argv)

    try:
        policy = load_policy()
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
        for note in result["notes"]:
            print(f"  note    {note}")
    return 0 if result["verdict"] in ("ok", "warn") else 2


if __name__ == "__main__":
    sys.exit(main())
