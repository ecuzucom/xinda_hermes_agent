#!/usr/bin/env python3
"""发布前密钥扫描：只报「某文件某行存在某种形态的凭据」，绝不输出命中值。

为什么值不能进输出：扫描结果会被贴进 PR / 聊天 / 日志，一条真值一旦出现在
报告里就完成了一次泄露。因此本脚本的默认防线是**结构性**的：
  * 每条命中只打印 路径:行号 + 规则名 + 掩码样本（前缀 2 字符 + 长度）；
  * 掩码函数在打印之前执行，报告里不存在原值可被"忘记删掉"的路径；
  * 二进制文件、超阈值大文件、以及命中值本身都不进 stdout。

用法：
    python3 scripts/check_secrets.py [目标目录|文件] [--json] [--fail-zero]
                                    [--max-file-kb 512] [--exclude PATTERN ...]
                                    [--high-only]
退出码：
    0  无命中
    1  有命中（发布阻断）；或 --fail-zero 下"零命中"（说明扫描器成了摆设）
    2  用法/参数错误
    3  目标不存在
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys

# ── 跳过的目录（运行产物 / 依赖树 / 演练现场）────────────────────────
SKIP_DIRS = {
    ".git", ".demo", ".snapshot", "state", "__pycache__", ".pytest_cache",
    "node_modules", ".venv", "venv", ".mypy_cache", ".ruff_cache", "dist",
    "build", ".idea", ".vscode", "site-packages", ".tox",
}
SKIP_SUFFIX = (
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".woff", ".woff2", ".ttf",
    ".so", ".pyc", ".pyo", ".bin", ".tar", ".gz", ".tgz", ".zip", ".whl",
    ".min.js", ".min.css", ".map",
)

# ── 形态规则（顺序即优先级：专用规则先命中，泛化规则兜底）────────────
# 每条: (规则名, 编译好的正则)。**正则里不出现任何真实凭据样本**，
# 只有形态描述；本文件因此不会自扫出自命中。
RULES = (
    ("private-key-block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("private-key-block", re.compile(r"-----BEGIN (OPENSSH|RSA|EC|DSA) PRIVATE KEY-----")),
    ("aws-access-key-id", re.compile(r"\b(AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b")),
    ("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("github-fine-grained-token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("openai-style-key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("jwt-like-token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("credentials-in-url", re.compile(
        r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:[^/\s:@]{3,}@")),
    ("secret-assignment", re.compile(
        r"""(?ix)\b(?:app[_-]?secret|client[_-]?secret|api[_-]?key|apikey|
            access[_-]?key|secret[_-]?key|private[_-]?key|auth[_-]?token|
            bearer[_-]?token|password|passwd|pwd)\b\s*[:=]\s*
            ["']?(?!\${?[A-Z_]}|\{\{|\$\()[^"'#\s]{6,}""")),
    ("base64-blob", re.compile(r"\b[A-Za-z0-9+/]{24,120}={0,2}\b")),
    ("hex-token", re.compile(r"\b[0-9a-fA-F]{32,128}\b")),
)

# 泛化规则的可信度更低，单独一档，便于人工只看专用命中
LOW_CONFIDENCE = {"secret-assignment", "base64-blob", "hex-token"}
# 明显不是凭据的高熵串（占位符、示例、路径片段）
ENTROPY_ALLOW = re.compile(
    r"(?i)(example|placeholder|your[_-]|xxx+|<[^>]*>|\.\.\.|changeme|"
    r"node_modules|schema|javascript|application|text/plain|"
    r"sha256|sha512|md5sum|checksum|integrity|http|https)")


def entropy(token: str) -> float:
    """Shannon 熵（bit/char）。长度加权后用于筛掉低随机串。"""
    if not token:
        return 0.0
    counts: dict = {}
    for ch in token:
        counts[ch] = counts.get(ch, 0) + 1
    total = len(token)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def looks_random(token: str, rule: str = "") -> bool:
    """随机串形状判定：高熵 + 字符类别混合。

    普通路径与散文是"单一字符类别 + 分隔符"，真凭据是"大小写 + 数字混合"。
    混合类别这条比纯熵值更有区分力，因此两者都要满足才报（泛化规则允许漏报，
    不允许把每个 src/belt/... 都报成凭据——噪声会让人直接关掉扫描）。
    """
    if ENTROPY_ALLOW.search(token):
        return False
    has_digit = any(c.isdigit() for c in token)
    has_alpha = any(c.isalpha() for c in token)
    if rule == "hex-token":
        return has_digit and has_alpha and entropy(token) >= 3.5
    if entropy(token) < 4.0:
        return False
    return has_digit and any(c.isupper() for c in token) \
        and any(c.islower() for c in token)



def mask(token: str) -> str:
    """掩码：只留前 2 个字符与长度，够定位形态，不够还原价值。"""
    head = token[:2] if len(token) >= 2 else token[:1]
    return f"{head}*** (len={len(token)})"


def scan_file(path: str, max_bytes: int) -> list:
    try:
        if os.path.getsize(path) > max_bytes:
            return [{"file": path, "line": 0, "rule": "oversized-file-skipped",
                     "masked": "", "note": f">{max_bytes} B，未扫描"}]
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        return [{"file": path, "line": 0, "rule": "unreadable", "masked": "",
                 "note": type(exc).__name__}]
    if b"\x00" in raw[:4096]:
        return []  # 二进制：跳过（不把内容读进内存，更不打印）
    text = raw.decode("utf-8", errors="replace")
    hits = []
    seen_line_rule = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in RULES:
            for m in pattern.finditer(line):
                token = m.group(0)
                if rule_name in ("base64-blob", "hex-token"):
                    if not looks_random(token, rule_name):
                        continue
                elif rule_name == "secret-assignment" and ENTROPY_ALLOW.search(token):
                    continue
                key = (lineno, rule_name, m.start())
                if key in seen_line_rule:
                    continue
                seen_line_rule.add(key)
                hits.append({"file": path, "line": lineno, "rule": rule_name,
                             "masked": mask(token) if rule_name != "oversized-file-skipped" else "",
                             "confidence": "low" if rule_name in LOW_CONFIDENCE else "high"})
                break  # 每行每规则一条
    return hits


def walk(target: str, excludes: list, max_bytes: int) -> list:
    findings = []
    for root, dirs, files in os.walk(target):
        dirs[:] = [d for d in sorted(dirs)
                   if d not in SKIP_DIRS and not any(
                       re.search(p, os.path.join(root, d)) for p in excludes)]
        for name in sorted(files):
            full = os.path.join(root, name)
            if name.endswith(SKIP_SUFFIX):
                continue
            if any(re.search(p, full) for p in excludes):
                continue
            if os.path.islink(full):
                continue
            findings.extend(scan_file(full, max_bytes))
    return findings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="发布前凭据形态扫描（不打印值）")
    parser.add_argument("target", nargs="?", default=".", help="扫描目录（默认当前目录）")
    parser.add_argument("--json", action="store_true", help="机器可读输出（仍不含值）")
    parser.add_argument("--max-file-kb", type=int, default=512)
    parser.add_argument("--exclude", action="append", default=[],
                        help="正则，匹配路径即跳过（可重复）")
    parser.add_argument("--high-only", action="store_true",
                        help="只报高置信命中（忽略泛化/熵值规则）")
    parser.add_argument("--fail-zero", action="store_true",
                        help="零命中也算失败：自检「扫描器不是摆设」时用（tests 里钉着）")
    args = parser.parse_args(argv)

    if not os.path.exists(args.target):
        print(f"ERROR 目标不存在: {args.target}", file=sys.stderr)
        return 3

    limit = args.max_file_kb * 1024
    if os.path.isdir(args.target):
        hits = walk(args.target, args.exclude, limit)
    else:
        # 显式点名的单个文件（如 .gitignore）也要扫，不受后缀白名单影响
        hits = ([] if any(re.search(p, args.target) for p in args.exclude)
                else scan_file(args.target, limit))
    if args.high_only:
        hits = [h for h in hits if h.get("confidence") != "low"]

    by_rule: dict = {}
    for h in hits:
        by_rule[h["rule"]] = by_rule.get(h["rule"], 0) + 1

    if args.json:
        print(json.dumps({"target": os.path.abspath(args.target),
                          "count": len(hits), "by_rule": by_rule,
                          "fail_zero": bool(args.fail_zero and not hits),
                          "findings": hits}, ensure_ascii=False, indent=2))
    else:
        for h in hits:
            extra = f"  note={h['note']}" if h.get("note") else ""
            conf = h.get("confidence", "high")
            if h["line"]:
                print(f"{h['file']}:{h['line']}  RULE={h['rule']}  "
                      f"CONF={conf}  SAMPLE={h['masked']}{extra}")
            else:
                print(f"{h['file']}  RULE={h['rule']}{extra}")
        print(f"SECRET_SCAN target={os.path.abspath(args.target)} "
              f"hits={len(hits)} rules=" +
              ",".join(f"{k}:{v}" for k, v in sorted(by_rule.items())))
        print("NOTE 只报位置与形态，不报值；发现凭据请走人工轮换，值永不进对话/日志/提交。")

    if hits:
        return 1
    if args.fail_zero:
        print("FAIL_ZERO 零命中：要么真的干净，要么规则失效。"
              "自检（扫描器不是摆设）按失败处理。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
