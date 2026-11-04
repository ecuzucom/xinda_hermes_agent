"""基础工具：时间归一、摘要指纹、密钥脱敏、原子写。

入库文本要过三道，各管一件事：
- **脱敏**只保证"值不外泄"：命中的密钥替换成 `[REDACTED_*]`。
- **抹现场**保证"本机拓扑与账号名不外泄"：绝对路径换成 `~/`/`<ws>/`，账号名换成
  `<user>`。这一道是开源发布的前提——库里带本机账号名的报告一旦推出去就收不回。
- **摘要**保证"原文不进库"：入库的只有 sha1 指纹 + 截断后的短摘要文本。
三者一起用，任何一条链路（DB / 报告 / 导出）都不会带回真实密钥、本机现场或大段原文。
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable, Iterator

# ── 脱敏规则（形态描述，不含任何真实样本）────────────────────────────
SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{12,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(api[_-]?key|apikey|access[_-]?token|auth[_-]?token|"
                r"secret|client[_-]?secret|password|passwd|pwd)"
                r"(\s*[:=]\s*[^\s,;\"'\[}]{4,})"), r"\1=[REDACTED_CRED]"),
    (re.compile(r"(?i)\b(FEISHU_APP_SECRET|FEISHU_APP_ID|OPENAI_API_KEY|"
                r"ANTHROPIC_API_KEY|DEEPSEEK_API_KEY)(\s*[:=]\s*)(\S+)"), r"\1\2[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}\b"),
     "[REDACTED_JWT]"),
)

# 绝对路径里的用户目录/工作根：入库时统一抹成占位符，避免本机拓扑外泄
_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"/(?:home|Users)/[\w.\-]+/"), "~/"),
    (re.compile(r"/(?:tools|mnt|opt/work|workspace|srv|var/lib)/[\w.\-]+/"), "<ws>/"),
)

# ── 本机账号名 ──────────────────────────────────────────────────────
# 门槛与 scripts/check_privacy.py 的 build_username_rule 同源：太短或是通用词就
# 不当账号名。放松这条会把正文里的 user / admin 全抹成占位符，数据可用性归零，
# 发布闸也会到处误报；两边判定不一致则会出现「闸说干净、库里带名」的分裂——
# tests/test_board.py 有一条用例专门拿同一批候选喂两边。
_GENERIC_USERNAMES = frozenset({"root", "user", "admin"})
_MIN_USERNAME_LEN = 3
USER_PLACEHOLDER = "<user>"

MAX_TEXT = 4000


def detect_usernames(candidates: Iterable[str | None]) -> tuple[str, ...]:
    """从候选里挑出真能标识到本机某个人的账号名（去重、保序）。"""
    out: list[str] = []
    for raw in candidates:
        name = (raw or "").strip()
        if len(name) < _MIN_USERNAME_LEN or name.lower() in _GENERIC_USERNAMES:
            continue
        if name not in out:
            out.append(name)
    return tuple(out)


def _local_candidates() -> list[str]:
    """拿本机账号名的几条路都试一遍，因为它们各自都会失效：容器里常没有 $USER，
    getpass 在 uid 对不上 /etc/passwd 时抛异常，而 $HOME 通常还在。"""
    names = [os.environ.get("USER"), os.environ.get("LOGNAME")]
    try:
        names.append(getpass.getuser())
    except Exception:
        pass
    home = (os.environ.get("HOME") or os.path.expanduser("~")).rstrip("/")
    if home:
        names.append(os.path.basename(home))
    return [n for n in names if n]


LOCAL_USERNAMES: tuple[str, ...] = detect_usernames(_local_candidates())


def username_patterns(names: Iterable[str] = LOCAL_USERNAMES
                      ) -> tuple[re.Pattern[str], ...]:
    """账号名 → 词边界正则。

    边界用 `\\b`，不照搬发布闸的 `(?<![\\w.-])`：qoder 的 project_id 是
    `-home-<账号>` 短横线形态，把 `-`/`.` 排除在边界外就正好漏掉这一类，
    而它恰恰是落库最多的一种（会一路穿到 rollup / 报告 / CSV / Web）。
    """
    return tuple(re.compile(r"(?i)\b" + re.escape(n) + r"\b") for n in names if n)


_USERNAME_PATTERNS = username_patterns()


def redact(text: Any) -> str:
    """把密钥形态替换成占位符；非字符串按 str 处理。"""
    out = text if isinstance(text, str) else ("" if text is None else str(text))
    for pat, repl in SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def scrub_paths(text: str) -> str:
    """抹掉本机现场信息：绝对路径拓扑 + 账号名，只留相对结构与占位符。

    先路径后账号名：`/home/<账号>/x` 被路径规则整体换成 `~/x`，账号名压根不参与
    匹配；剩下的短横线 slug、主机名、邮箱、无尾斜杠的家目录再交给账号名规则兜。
    """
    out = text or ""
    for pat, repl in _PATH_PATTERNS:
        out = pat.sub(repl, out)
    for pat in _USERNAME_PATTERNS:
        out = pat.sub(USER_PLACEHOLDER, out)
    return out


def safe_text(text: Any, limit: int = MAX_TEXT) -> str:
    """入库用文本：脱敏 → 抹现场 → 截断。"""
    out = scrub_paths(redact(text))
    if len(out) > limit:
        out = out[:limit] + "…"
    return out


def sha1(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8", "replace")).hexdigest()


def digest(text: Any, n: int = 16) -> str:
    """内容指纹：同内容同指纹，跨 CLI 可比。"""
    payload = text if isinstance(text, str) else json.dumps(text, sort_keys=True,
                                                           ensure_ascii=False, default=str)
    return sha1(payload)[:n]


def head(text: Any, n: int = 120) -> str:
    """短摘要：单行化 + 截断（用于列表展示）。"""
    out = safe_text(text, limit=max(n * 4, 200)).replace("\n", " ").strip()
    return out[:n]


_ISO_TS = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})")


def norm_ts(ts: Any) -> str:
    """时间戳归一为 `YYYY-MM-DDTHH:MM:SS`（本地时区）。

    各家形态：epoch float（Hermes）、epoch 毫秒、ISO-8601（Z 或空格分隔）。
    解析不了就返回空串——宁可缺时间，不可让整条记录因时间格式被丢弃。
    """
    if ts is None or isinstance(ts, bool):
        return ""
    if isinstance(ts, (int, float)):
        sec = float(ts)
        if sec > 1e11:          # 毫秒
            sec /= 1000.0
        try:
            return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(sec))
        except (OverflowError, OSError, ValueError):
            return ""
    s = str(ts).strip()
    if not s:
        return ""
    if s.isdigit():
        return norm_ts(int(s))
    m = _ISO_TS.match(s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}:{m.group(5)}:{m.group(6)}"
    return s[:19]


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def parse_ts(text: str) -> float:
    """把归一后的时间串还原成 epoch 秒；失败返回 0.0。"""
    if not text:
        return 0.0
    try:
        return time.mktime(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError, OSError):
        return 0.0


def iter_jsonl(path: Path, max_bytes: int = 8_000_000) -> Iterator[dict]:
    """逐行读 JSONL；单行解析失败跳过（坏行不该让整文件不可读）。"""
    try:
        if path.stat().st_size > max_bytes:
            return
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def text_of(content: Any) -> str:
    """把各家 message.content 的多种形态压成纯文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                val = (item.get("text") or item.get("content")
                       or item.get("input") or item.get("name") or "")
                if isinstance(val, (dict, list)):
                    val = text_of(val)
                parts.append(str(val))
        return " ".join(p for p in parts if p)
    if isinstance(content, dict):
        return str(content.get("text") or content.get("content") or "")
    return str(content)


def atomic_write(path: Path, text: str) -> None:
    """原子写：先写临时文件再 replace，避免半截文件被下游读到。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def append_jsonl(path: Path, rows: Iterable[dict]) -> int:
    """追加 JSONL（每行一条），返回写入条数。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            count += 1
    return count


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)