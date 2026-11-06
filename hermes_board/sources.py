"""只读源发现：定位各套 CLI 的会话/任务存储，增量指纹。

三条硬规则：
1. **只读**：本模块只做 `stat`/`read`，不创建、不改写、不删除源文件。
2. **不越界**：每个源文件必须落在该 CLI 的根目录内，符号链接逃逸一律拒绝。
3. **有预算**：文件数、单文件字节、总字节都有上限，避免把几十 GB 的目录读穿。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from .util import sha1

HOME = Path(os.environ.get("HERMES_BOARD_HOME", Path.home()))

MAX_FILES = int(os.environ.get("HERMES_BOARD_MAX_FILES", "1200"))
MAX_BYTES_PER_FILE = int(os.environ.get("HERMES_BOARD_MAX_FILE_BYTES", "8000000"))
MAX_TOTAL_BYTES = int(os.environ.get("HERMES_BOARD_MAX_TOTAL_BYTES", "400000000"))
DAY = 86400

# 归档标记：OpenClaw reset/delete 后会话文件会改名，历史没丢，只是改了名。
ARCHIVED_MARKERS = (".jsonl.deleted.", ".jsonl.reset.", ".deleted.", ".reset.",
                    ".bak", ".archive", ".jsonl.archived.")

# 控制文件不是转录。openclaw-legion 的会话目录里实测有 `<sid>.jsonl.lock`（内含残留
# pid）与 `<sid>.jsonl.tmp`，而 openclaw 源的 glob 是 `*/sessions/*.jsonl*`——`*` 收尾
# 会把它们一起收进来，解析器逐行读不到 JSON 就静默跳过，于是产出一条**空事件幻影会话**
# 进 sessions 表（判据见 tests/test_sources_control_files.py）。
CONTROL_SUFFIXES = (".lock", ".pid", ".tmp", ".swp")


def is_control_file(path: Path) -> bool:
    return path.suffix.lower() in CONTROL_SUFFIXES


def transcript_key(path: Path) -> str:
    """会话文件的事务标识：文件名里 `.jsonl` 之前的那一段（无则空串）。

    同一次会话的多个快照会共享这个 id。本机实测：`~/.openclaw/agents/main/sessions/`
    里 `<sid>.jsonl.reset.2026-03-23T21-11-58` 与 `…T21-14-30` 两份**逐字节相同**
    （2,723 行 / 5,303,762B），而 session_key 取的是文件名（含改名后缀），两份因此各
    自入库 ⇒ 同一份历史被算成两次会话（轮次、工具调用、错误都翻倍进分母）。
    """
    name = path.name
    cut = name.find(".jsonl")
    return name[:cut] if cut > 0 else ""

# kind: jsonl | json | sqlite；shape: 交给 adapters 里的哪个解析器；
# group（可省）: 同一套 CLI 的多个 store 用它归组，按 CLI 名筛选时一并命中。
SOURCES: dict[str, dict] = {
    "hermes": {
        "roots": [HOME / ".hermes"],
        "glob": "**/state.db",
        "kind": "sqlite",
        "shape": "hermes",
        "label": "Hermes Agent",
    },
    "openclaw": {
        "roots": [HOME / ".openclaw/agents"],
        "glob": "*/sessions/*.jsonl*",
        "kind": "jsonl",
        "shape": "openclaw",
        "label": "OpenClaw",
    },
    "codex": {
        "roots": [HOME / ".codex/sessions", HOME / ".codex"],
        "glob": "**/*.jsonl",
        "kind": "jsonl",
        "shape": "codex",
        "label": "Codex CLI",
        "top_level_only": {HOME / ".codex": ["history.jsonl"]},
    },
    "claude": {
        "roots": [HOME / ".claude/projects"],
        "glob": "**/*.jsonl",
        "kind": "jsonl",
        "shape": "anthropic",
        "label": "Claude Code",
    },
    "qoder-cn": {
        "roots": [HOME / ".qoder-cn/cache/projects"],
        "glob": "**/conversation-history/*/*.jsonl",
        "kind": "jsonl",
        "shape": "qoder",
        "label": "Qoder-CN",
    },
    # 事件流源：带 turn_id/loop_id/request_id/tool_call_id 四个关联 id 与权限、
    # 压缩、重试等过程信号。八态与工具链深挖靠它，转录型源给不出这个精度。
    "qoder-segments": {
        "roots": [HOME / ".qoder-cn/logs/sessions"],
        "glob": "*/*/segments/*.jsonl",
        "kind": "jsonl",
        "shape": "segments",
        "label": "Qoder-CN 事件流",
    },
    "oagent": {
        "roots": [HOME / ".oagent/logs/sessions"],
        "glob": "*/*/segments/*.jsonl",
        "kind": "jsonl",
        "shape": "segments",
        "label": "OAgent（本机 Ollama）",
    },
    # 规划态任务清单：给出「排队中」与依赖关系，与 segments 的执行态互补
    "qoder-plan": {
        "roots": [HOME / ".qoder-cn/tasks"],
        "glob": "*/[0-9]*.json",
        "kind": "json",
        "shape": "plan",
        "label": "Qoder-CN 任务清单",
    },
    "opencode": {
        "roots": [HOME / ".local/state/opencode"],
        "glob": "*.jsonl",
        "kind": "jsonl",
        "shape": "opencode",
        "label": "OpenCode 提示词历史",
    },
    # OpenCode v2 的会话真源是 SQLite（session_v2 + session_message），提示词历史
    # 只是 TUI 的输入缓冲。两个源同属一套 CLI，用 group 归组：`--cli opencode`
    # 一次把两个 store 都选中，否则按 CLI 名字筛会把会话库漏掉。
    "opencode-db": {
        "roots": [HOME / ".local/share/opencode"],
        "glob": "opencode.db",
        "kind": "sqlite",
        "shape": "opencode",
        "group": "opencode",
        "label": "OpenCode 会话库",
    },
}


@dataclass
class SourceFile:
    cli: str
    path: Path
    kind: str
    shape: str
    size: int = 0
    mtime: float = 0.0
    fingerprint: str = ""
    archived: bool = False
    warnings: list[str] = field(default_factory=list)

    @property
    def ref(self) -> str:
        return f"{self.cli}:{self.path}"


def safe_under(path: Path, root: Path) -> bool:
    """路径必须落在 root 内（解析符号链接后判定）。"""
    try:
        rp = path.resolve(strict=False)
        rr = root.resolve(strict=False)
    except (OSError, RuntimeError):
        return False
    return str(rp) == str(rr) or str(rp).startswith(str(rr) + os.sep)


def is_archived(path: Path) -> bool:
    return any(marker in path.name for marker in ARCHIVED_MARKERS)


def wal_signal(path: Path) -> str:
    """SQLite 侧写 WAL 的大小与时间。

    WAL 模式的库在 checkpoint 之前主文件不动、mtime 不变，新会话只落在 -wal 里；
    只按主文件算指纹，增量采集就会把「已经写了但没落主库」的会话判成没变化。
    """
    try:
        st = path.with_name(path.name + "-wal").stat()
    except OSError:
        return "nowal"
    return f"{st.st_size}:{int(st.st_mtime)}"


def fingerprint_file(path: Path, size: int, mtime: float, extra: str = "") -> str:
    """源文件指纹：内容头 + 大小 + mtime（sqlite 源再加 WAL 信号）。

    只读前 4KB：够区分两次不同写入，又不用把 200MB 的文件读完。
    """
    head_bytes = b""
    try:
        with path.open("rb") as fh:
            head_bytes = fh.read(4096)
    except OSError:
        pass
    return sha1(f"{size}:{int(mtime)}:{head_bytes.hex()}:{extra}")[:20]


def _iter_source_files(cli: str, spec: dict) -> list[Path]:
    out: list[Path] = []
    for root in spec["roots"]:
        if not root.is_dir():
            continue
        allow_names = (spec.get("top_level_only") or {}).get(root)
        if allow_names:
            for name in allow_names:
                candidate = root / name
                if candidate.is_file() and not is_control_file(candidate):
                    out.append(candidate)
            continue
        try:
            for candidate in root.glob(spec["glob"]):
                if not candidate.is_file():
                    continue
                if is_control_file(candidate):
                    continue
                if not safe_under(candidate, root):
                    continue
                out.append(candidate)
        except OSError:
            continue
    return out


def discover(clis: list[str] | None = None, since_days: int = 0,
             max_files: int = MAX_FILES) -> list[SourceFile]:
    """发现待采集的源文件（已按修改时间倒序，受文件数上限约束）。

    since_days: 只看最近 N 天内修改过的文件；0 = 不限（仍然有文件数上限）。
    """
    names = [c.strip() for c in (clis or []) if c.strip()]
    if names:
        known = [c for c in names if c in SOURCES]
        if not known:
            return []
        # group：同一套 CLI 的多个 store（如 OpenCode 的提示词历史 + 会话库）一起命中；
        # 点名某个 store 也仍然选得中它自己。
        keys = [k for k in SOURCES
                if k in known or (SOURCES[k].get("group") or k) in known]
    else:
        keys = list(SOURCES)
    cutoff = time.time() - since_days * DAY if since_days else 0.0
    found: list[SourceFile] = []
    for cli in keys:
        spec = SOURCES[cli]
        paths = _iter_source_files(cli, spec)
        rows: list[SourceFile] = []
        for path in paths:
            try:
                st = path.stat()
            except OSError:
                continue
            extra = ""
            stamp = st.st_mtime
            if spec["kind"] == "sqlite":
                extra = wal_signal(path)
                if extra != "nowal":
                    stamp = max(stamp, float(extra.rsplit(":", 1)[1]))
            if cutoff and stamp < cutoff:
                continue
            sf = SourceFile(cli=cli, path=path, kind=spec["kind"], shape=spec["shape"],
                            size=st.st_size, mtime=stamp,
                            archived=is_archived(path))
            if st.st_size > MAX_BYTES_PER_FILE:
                sf.warnings.append("oversized")
                sf.fingerprint = fingerprint_file(path, st.st_size, stamp, extra)
                rows.append(sf)
                continue
            sf.fingerprint = fingerprint_file(path, st.st_size, stamp, extra)
            rows.append(sf)
        rows.sort(key=lambda r: r.mtime, reverse=True)
        found.extend(_fold_duplicate_snapshots(rows)[:max_files])
    return found


def _fold_duplicate_snapshots(rows: list[SourceFile]) -> list[SourceFile]:
    """同一会话 id 且字节数相同的多个快照只采最新一份，其余折叠并在留下的那条上留痕。

    rows 已按 mtime 倒序，所以第一个见到的就是最新那份。字节数相同才折叠：大小不同的
    两份是同一会话的不同时期（reset 前的快照更短），丢掉旧的等于丢历史。
    """
    kept: list[SourceFile] = []
    slots: dict[tuple[str, int], SourceFile] = {}
    counts: dict[tuple[str, int], int] = {}
    for row in rows:
        key = transcript_key(row.path)
        slot = (key, row.size) if key and row.kind == "jsonl" else None
        if slot is None:
            kept.append(row)
            continue
        if slot in slots:
            counts[slot] += 1
            continue
        slots[slot] = row
        counts[slot] = 1
        kept.append(row)
    for slot, row in slots.items():
        if counts[slot] > 1:
            row.warnings.append(f"duplicate_snapshot={counts[slot]}")
    return kept


def budget_of(files: list[SourceFile]) -> dict:
    total = sum(f.size for f in files if "oversized" not in f.warnings)
    return {"files": len(files), "bytes": total, "mb": round(total / 1048576, 1),
            "oversized": sum(1 for f in files if "oversized" in f.warnings)}


def inventory(clis: list[str] | None = None) -> dict:
    """只读盘点：每套 CLI 的源是否存在、文件数、体量、归档比例、最新修改时间。

    供 `hermes-board sources` 使用，是数据源盘点的运行时口径。
    """
    out: dict[str, dict] = {}
    for cli, spec in SOURCES.items():
        paths = _iter_source_files(cli, spec)
        total = 0
        latest = 0.0
        archived = 0
        for path in paths:
            try:
                st = path.stat()
            except OSError:
                continue
            total += st.st_size
            latest = max(latest, st.st_mtime)
            if is_archived(path):
                archived += 1
        out[cli] = {
            "label": spec.get("label", cli),
            "kind": spec["kind"],
            "present": any(root.is_dir() for root in spec["roots"]),
            "files": len(paths),
            "files_archived": archived,
            "files_live": len(paths) - archived,
            "mb": round(total / 1048576, 1),
            "latest_mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(latest))
            if latest else None,
        }
    return out