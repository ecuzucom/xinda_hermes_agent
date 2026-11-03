#!/usr/bin/env python3
"""发布前私有信息扫描：只报位置与类别，不回显命中内容。

要扫的四类"本机/内网才有的东西"：
  1. 本机账号名（默认取 $USER，可用 --username 追加）
  2. 绝对家目录与工作根路径（默认 /home、/tools、/Users、/mnt、/opt/work）
  3. 内网地址（RFC1918、link-local）与内网域名后缀（.lan/.corp/.internal/.local）
  4. 数据库/中间件连接串（jdbc 与各 scheme 形态的 URI）
为什么也不回显内容：路径与主机名本身就是靶子信息（攻击面测绘、用户名枚举），
把命中行打印出来等于把私有信息复制进终端历史与 CI 日志。

用法：
    python3 scripts/check_privacy.py [目标目录|文件] [--username NAME]
                                     [--abs-prefix /p/] [--json]
                                     [--allow-rule internal-hostname]
                                     [--exclude PATTERN]
退出码：0 无命中 / 1 有命中 / 2 参数错误 / 3 目标不存在
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys

SKIP_DIRS = {
    ".git", ".demo", ".snapshot", "state", "__pycache__", ".pytest_cache",
    "node_modules", ".venv", "venv", ".mypy_cache", ".ruff_cache", "dist",
    "build", ".idea", ".vscode", "site-packages", ".tox",
}
SKIP_SUFFIX = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".woff",
               ".woff2", ".ttf", ".so", ".pyc", ".pyo", ".bin", ".tar",
               ".gz", ".tgz", ".zip", ".whl", ".min.js", ".map")

# 通用占位前缀不算私有（示例里就该用这种）
ALLOWED_ABS = re.compile(r"^/(srv|var|opt/demo|tmp/agentops-demo)/")
# git 身份/邮箱字段：里面的合成域名是夹具，不是内网主机名
EMAIL_CONTEXT = re.compile(r"(?i)\b(user\.?email|committer|author|e-?mail)\b")

RULES = (
    ("local-home-path", re.compile(r"/(?:home|Users)/[\w.-]{2,}/")),
    ("workspace-abs-path", re.compile(r"/(?:tools|mnt|opt/work|workspace)/[\w.-]+/")),
    ("private-user-dir", re.compile(r"/(?:root|home)/\.[\w-]+/")),
    ("rfc1918-address", re.compile(r"\b(?:10|172\.1[6-9]|172\.2[0-9]|172\.31|192\.168)\.\d{1,3}\.\d{1,3}\b")),
    ("link-local-address", re.compile(r"\b169\.254\.\d{1,3}\.\d{1,3}\b")),
    ("internal-hostname", re.compile(r"\b[\w-]+\.(?:lan|corp|internal|local|intra)\b")),
    ("datastore-uri", re.compile(r"(?:postgres|postgresql|mysql|mariadb|mongodb|mssql|oracle|redis|amqp|clickhouse|jdbc:[\w-]+)://", re.I)),
    ("ssh-target", re.compile(r"\bssh\s+[\w.-]+@[\w.-]+\b")),
)
# 默认不报的形态没有；如需临时放宽用 --allow-rule
DISABLED_BY_DEFAULT: set = set()


def mask(token: str) -> str:
    head = token[:2] if len(token) >= 2 else token[:1]
    return f"{head}*** (len={len(token)})"


def build_username_rule(names: list) -> list:
    rules = []
    for name in names:
        if not name or len(name) < 3 or name in {"root", "user", "admin"}:
            continue
        rules.append(("local-username",
                      re.compile(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])")))
    return rules


def scan_file(path: str, rules: list, max_bytes: int) -> list:
    try:
        if os.path.getsize(path) > max_bytes:
            return []
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return []
    if b"\x00" in raw[:4096]:
        return []
    text = raw.decode("utf-8", errors="replace")
    hits = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for entry in rules:
            name, pattern = entry[0], entry[1]
            for m in pattern.finditer(line):
                token = m.group(0)
                if name in ("local-home-path", "workspace-abs-path",
                            "private-user-dir") and ALLOWED_ABS.search(token):
                    continue
                if (name == "internal-hostname" and line[:m.start()].endswith("@")
                        and EMAIL_CONTEXT.search(line)):
                    # 身份/邮箱字段里的合成域（user.email = test@agentops.<fixture>）
                    # 是夹具，不是内网主机名；被**寻址**的主机（被寻址的远端主机）照报。
                    continue
                hits.append({"file": path, "line": lineno, "rule": name,
                             "masked": mask(token)})
                break
    return hits


def walk(target: str, rules: list, excludes: list, max_bytes: int) -> list:
    findings = []
    for root, dirs, files in os.walk(target):
        dirs[:] = [d for d in sorted(dirs)
                   if d not in SKIP_DIRS and not any(
                       re.search(p, os.path.join(root, d)) for p in excludes)]
        for name in sorted(files):
            full = os.path.join(root, name)
            if name.endswith(SKIP_SUFFIX) or os.path.islink(full):
                continue
            if any(re.search(p, full) for p in excludes):
                continue
            findings.extend(scan_file(full, rules, max_bytes))
    return findings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="发布前私有信息扫描（不打印内容）")
    parser.add_argument("target", nargs="?", default=".")
    parser.add_argument("--username", action="append", default=[],
                        help="额外要扫的账号名/人名（可重复）")
    parser.add_argument("--abs-prefix", action="append", default=[],
                        help="额外要扫的绝对路径前缀（可重复，形如 /srv/proj/）")
    parser.add_argument("--allow-rule", action="append", default=[],
                        help="停用某条规则（可重复）")
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--max-file-kb", type=int, default=512)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if not os.path.exists(args.target):
        print(f"ERROR 目标不存在: {args.target}", file=sys.stderr)
        return 3

    names = list(dict.fromkeys(
        [os.environ.get("USER", ""), getpass.getuser()] + args.username))
    rules = build_username_rule(names) + list(RULES)
    for prefix in args.abs_prefix:
        rules.append(("custom-abs-path", re.compile(re.escape(prefix))))
    blocked = set(args.allow_rule) | DISABLED_BY_DEFAULT
    rules = [(n, p) for n, p in rules if n not in blocked]

    limit = args.max_file_kb * 1024
    if os.path.isdir(args.target):
        findings = walk(args.target, rules, args.exclude, limit)
    elif any(re.search(p, args.target) for p in args.exclude):
        findings = []
    else:
        findings = scan_file(args.target, rules, limit)
    by_rule: dict = {}
    for f in findings:
        by_rule[f["rule"]] = by_rule.get(f["rule"], 0) + 1

    if args.json:
        print(json.dumps({"target": os.path.abspath(args.target),
                          "count": len(findings), "by_rule": by_rule,
                          "findings": findings}, ensure_ascii=False, indent=2))
    else:
        for f in findings:
            print(f"{f['file']}:{f['line']}  RULE={f['rule']}  SAMPLE={f['masked']}")
        print(f"PRIVACY_SCAN target={os.path.abspath(args.target)} "
              f"hits={len(findings)} rules=" +
              ",".join(f"{k}:{v}" for k, v in sorted(by_rule.items())))
        print(f"RULES_ACTIVE=" + ",".join(sorted({r[0] for r in rules})))

    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
