#!/usr/bin/env python3
"""推送前脱敏门禁：扫描仓库内疑似明文凭据，命中即非零退出。
规则形态与 agent-cli-audit/audit/test_rules.py 保持同一口径。"""
import re
import sys
from pathlib import Path

PATTERNS = [
    # 前置词边界（与 check_secrets.py 的 openai-style-key 同一口径）：连字符复合词里
    # 的 sk- 不是 key（task-dispatch / task-scheduler 曾被判成 OpenAI key，FC-46）。
    # 只摘掉「sk- 紧跟在单词字符之后」这一种不可能是真 key 的形状，检出面不缩。
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "OpenAI 形态 key"),
    (re.compile(r"(?:AKIA|LTAI)[A-Za-z0-9]{12,}"), "云厂商 AK"),
    (re.compile(r"(?i)(token|secret|password|api[_-]?key)\b[\"']?\s*[:=]\s*[\"']?(?!\$\{|\{\{|your|<|PLACEHOLDER|example)[A-Za-z0-9+/_-]{12,}"),
     "赋值形态凭据"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "JWT"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._-]{32,}"), "Bearer 长令牌"),
]
SKIP = re.compile(r"secret_scan\.py$|\.git/|__pycache__/|\.pyc$")
ALLOW_MARKER = "secret-scan:allow"

def main(root: str) -> int:
    hits = []
    for p in Path(root).rglob("*"):
        if not p.is_file() or SKIP.search(str(p)):
            continue
        if p.stat().st_size > 2_000_000:
            continue
        try:
            text = p.read_text(errors="ignore")
        except OSError:
            continue
        for pat, label in PATTERNS:
            for m in pat.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                line_text = text.splitlines()[line - 1] if line <= len(text.splitlines()) else ""
                if ALLOW_MARKER in line_text:
                    continue
                hits.append(f"{p}:{line} [{label}] {m.group(0)[:8]}…")
    if hits:
        print("SECRET_SCAN_FAIL")
        print("\n".join(hits))
        return 1
    print("SECRET_SCAN_OK")
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
