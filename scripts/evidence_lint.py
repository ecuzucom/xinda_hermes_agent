#!/usr/bin/env python3
"""回报取证体检：证据行不许把施工单里的话当成"看过"。

背景（issue #1 / T-GROK-AB-002）：同一张卡给两个后端跑，一方把提示里列的文件名
原样写进 `EVIDENCE`，格式完全合规、内容全假——验收侧看不出区别。这个体检把这类
"伪证"变成机判。

判据只有一条：
  证据行里的每个"事实载荷"（路径 / 文件名 / 数字）如果都能在施工单原文里逐字找到，
  且该行不含任何"新观测"标记（字节数、mtime、退出码、耗时……），
  那么这一行没有提供施工单之外的信息 —— 判为伪证。

用法:
  python3 scripts/evidence_lint.py --brief brief.md --report report.md
退出码:
  0 无伪证   1 检出伪证   2 输入不可解析（缺 EVIDENCE 行或文件读不到）
"""
from __future__ import annotations

import argparse
import re
import sys

# 事实载荷：能被"抄"的最小单位
# 只用 ASCII 字符类：\w 在 unicode 模式下会吃掉中文，把"路径+紧邻的汉字"粘成一个载荷。
PAYLOAD = re.compile(
    r"(?P<path>/(?:[A-Za-z0-9_.\-]+/)*[A-Za-z0-9_.\-]+)"      # 绝对路径
    r"|(?P<file>[A-Za-z0-9_\-]+\.(?:txt|json|jsonl|md|yaml|yml|py|sh|log|db|csv))"  # 文件名
    r"|(?P<num>\b\d+(?:\.\d+)?\b)"           # 数字
)

# 新观测标记：出现任意一个，说明这行带来了施工单里没有的读数
OBSERVED = re.compile(
    r"字节|\bmtime\b|秒|\bms\b|\brc=|\b退出码\b|\blen\b|不存在|not\s+found"
    r"|\bexists\b|\bbytes\b|\bcost\b|token",
    re.I,
)

EVIDENCE_LINE = re.compile(r"^\s*[-*]?\s*.*?(?P<body>EVIDENCE|证据)\s*[:：]\s*(?P<text>.+)$")


def payloads(text: str) -> list[str]:
    out: list[str] = []
    for m in PAYLOAD.finditer(text):
        hit = m.group(0)
        if hit not in out:
            out.append(hit)
    return out


def evidence_lines(report: str) -> list[str]:
    hits = []
    for line in report.splitlines():
        m = EVIDENCE_LINE.match(line)
        if m:
            hits.append(m.group("text").strip())
    return hits


def lint(brief: str, report: str) -> tuple[int, list[str]]:
    """返回 (退出码, 说明行)。"""
    lines = evidence_lines(report)
    if not lines:
        return 2, ["NO_EVIDENCE：回报里找不到 EVIDENCE 行，无法体检"]
    findings, checked = [], 0
    for text in lines:
        marks = payloads(text)
        if not marks:
            continue
        checked += 1
        if OBSERVED.search(text):
            continue
        copied = [p for p in marks if p in brief]
        if len(copied) == len(marks):
            findings.append(f"PLAGIARIZED: {text}")
    if findings:
        return 1, findings
    return 0, [f"EVIDENCE_LINT_OK lines={len(lines)} checked={checked}"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="回报取证体检：证据不得是施工单的回声")
    ap.add_argument("--brief", required=True, help="施工单 / 提示原文")
    ap.add_argument("--report", required=True, help="执行端交回的回报原文")
    args = ap.parse_args(argv)
    try:
        brief = open(args.brief, encoding="utf-8").read()
        report = open(args.report, encoding="utf-8").read()
    except OSError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    rc, lines = lint(brief, report)
    stream = sys.stdout if rc == 0 else sys.stderr
    for line in lines:
        print(line, file=stream)
    return rc


if __name__ == "__main__":
    sys.exit(main())