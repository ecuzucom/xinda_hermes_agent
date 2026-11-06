#!/usr/bin/env python3
"""模型通道的配置面审计：按 R11 五个面盘点，输出只允许路径/行号/名字。

三件被钉死的事（都对应一次真实失误，别当成通用「扫描器」随意改）
  1. **值永不出现在任何汇**（stdout、`--json`、`--out` 落盘报告、异常文本）。
     动机是 2026-11-05 的一次裸 `grep -r`：盘点「 kimi 还在哪些面被引用」时，
     命中面却是「名字里含 kimi 的凭据文件」，两行密钥值整行进了会话。
     所以凭据面只解析变量名与状态，其余汇在渲染后再过一次 `self_gate`。
  2. **「悬空」必须两级证据齐**：同段的 `models.mode`（merge ⇒ providers 是增量声明，
     不是白名单）+ 安装目录内置 provider 表的反查。缺任一级只报 `unknown`。
     动机是同日把 `minimax-cn/*` 误判成悬空并写进了记录层（候选教训 L-13）。
  3. **生成器/模板是强制面**：会把某档写回配置的 `cat >` / `tee` / `json.dump` /
     `config[...] =` 一律单列。只删路由不删模板 = 下一次运行就粘回来。

只读为本：`--disable` 也只打印建议动作，不写任何文件、不联网、不判凭据死活。

用法：
    python3 scripts/config_surface_audit.py --channel kimi [--channel minimax-cn ...]
                                            [--home DIR] [--root PATH ...]
                                            [--catalog GLOB ...] [--json] [--out FILE]
                                            [--disable] [--max-file-kb N]
退出码：0 正常 · 3 home/根不存在 · 4 自门禁命中（值差点离开工具）
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_secrets import RULES as SECRET_RULES, mask  # noqa: E402

try:
    import yaml
except ImportError:  # pragma: no cover - 本机 PyYAML 常驻，缺失即拒绝给结论
    yaml = None

CHANNEL_WORD = re.compile(r"[A-Za-z0-9._-]+")
REF_RE = re.compile(r"\b([A-Za-z0-9][A-Za-z0-9._-]*)/([A-Za-z0-9][A-Za-z0-9._+-]*)\b")
ASSIGN_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
ALIAS_KEY_RE = re.compile(r"alias", re.I)
MODE_RE = re.compile(r"""["']?\bmode\b["']?\s*[:=]\s*["']?([A-Za-z_]+)""")
WRITE_RES = (
    ("cat-redirect", re.compile(r"\bcat\s*>\s*[\"']?([^\s;\"'`|]+)")),
    ("tee", re.compile(r"\btee\s+(?:-a\s+)?[\"']?([^\s;\"'`|]+)")),
    ("python-open-write", re.compile(
        r"""open\(\s*[\"']([^\"']+)[\"']\s*,\s*[\"'][wa]\+?[\"']""")),
    ("json-dump", re.compile(r"json\.dump(?:s)?\(")),
    ("shell-redirect", re.compile(r"(?:cp|rsync|mv)\s+[^\n]*?\s([\"']?[^\s;\"']+config[^\s;\"']*)")),
    ("subscript-assign", re.compile(r"\b(config|cfg|data|conf)\[[^\]]{1,40}\]\s*=")),
)

CREDENTIAL_NAME_RE = re.compile(
    r"(^\.env$|^\.env\.|(^|[._-])env([._-]|$)|credential|secret|apikey|api_key)", re.I)
CONFIG_EXT = (".json", ".yaml", ".yml", ".toml")
SCRIPT_EXT = (".sh", ".bash", ".zsh", ".py")
RECORD_EXT = (".md", ".markdown", ".rst", ".txt")

MERGE_MODES = {"merge", "overlay", "increment", "append", "extend"}
ALLOWLIST_MODES = {"replace", "explicit", "allowlist", "whitelist", "only"}

# 生成器面的写入目标判据：只有「会把配置写回去」的目标才算模板（详见 classify 的脚本分支）
CONFIG_TARGET_RE = re.compile(
    r"(\.(json|ya?ml|yml|toml|env)\b|/config/|config\.|\.env\b|agents\.)", re.I)
COMMENT_RE = re.compile(r"""^(\#|//|\*|<!--|\||>)""")
# 配置里的「说明字段」承载的是留痕文字，不是路由（rate-limits.json 的 note 就是例子）
ANNOTATION_KEY_RE = re.compile(
    r"""^["']?(note|notes|comment|comments|reason|why|message|description|doc)["']?\s*[:=]""",
    re.I)

NOISE = (
    ("vendored-dependency", re.compile(
        r"[/](node_modules|site-packages|__pycache__|typeshed-fallback|lsp)[/]|\.pyi$")),
    ("upstream-catalog", re.compile(r"(^|/)models_dev_cache\.json$|/models\.json$")),
    ("hermes-install-tree", re.compile(r"/\.hermes/installs/")),
    ("transcript-cache", re.compile(r"/(cache|logs|state|sessions|projects)/|\.jsonl$")),
    ("editor-history", re.compile(
        r"/(User/History|workspaceStorage|chatEditingSessions|globalStorage|backups)/")),
    ("sandbox-copy", re.compile(r"/(sandboxes)/")),
    ("vcs", re.compile(r"/\.git/")),
    # 真机首跑（2026-11-05）暴露的三类假命中，都在**稀释信号**而不是提供证据：
    # 浏览器词库里 "kimi" 是人名/密码词条；agent 任务转录里模型名是对话内容；
    # 已退役的备份树不是活配置面，改它既不必要也会让人误以为还有路由。
    ("browser-data", re.compile(
        r"/(google-chrome|google-chrome-beta|microsoft-edge|chromium|brave|vivaldi|"
        r"ZxcvbnData|Default)/")),
    ("agent-task-record", re.compile(
        r"/(tasks|deliveries|queue|inbox|pending|memory)/[0-9a-f-]{8,}\.|/\.qoder-cn/tasks/|"
        r"/delivery-queue/|/\.hermes/pending/")),
    ("retired-backup", re.compile(r"/(retired|\.cydog_retired_backup[A-Za-z0-9_-]*)/")),
    ("staging-tmp", re.compile(r"/\.tmp/|/\.[a-z0-9_]+\.tmp/")),
)

# 自门禁只认「值形态」。base64-blob / hex-token 被排除是有意的：provider id、
# 编辑器 workspace hash、目录名都会命中，一个永远发红的门禁等于没有门禁（HC-22 同族）。
GATE_EXCLUDED_RULES = {"base64-blob", "hex-token"}
GATE_RULES = tuple((n, rx) for n, rx in SECRET_RULES if n not in GATE_EXCLUDED_RULES)

REDACTED = "<redacted>"

SURFACE_ORDER = ("route", "alias", "credential", "generator", "record")

# 默认只走这份清单（本卡约束「禁止全盘递归」）；清单外的面用 --root 显式点名
SCAN_SUBPATHS = (".hermes", ".openclaw", ".codex", ".claude", ".config",
                 ".qoder-cn", "openclaw")


def rel(root, path):
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return path


def redact(text):
    """渲染前脱敏：形态规则命中的一律换掉；`名字=值` 只在名字像凭据时才抹值。

    第二句是刻意的窄化：把任意 `key: "value"` 都抹掉会让报告失去可读性（模型名不是
    秘密），但放过 `*_API_KEY=` 就回到 HC-27 那次事故，所以判据取「名字形态像凭据」。
    """
    if not isinstance(text, str):
        text = str(text)
    out = text
    for _name, rule in SECRET_RULES:
        out = rule.sub(lambda m: mask(m.group(0)), out)
    out = re.sub(r"((?:[A-Za-z0-9_-]*(?:key|secret|token|password|passwd|credential)"
                 r"[A-Za-z0-9_-]*)\s*=\s*)[\"']?[^\s\"';]+",
                 lambda m: m.group(1) + REDACTED, out, flags=re.I)
    out = re.sub(r'("(?:[A-Za-z0-9_-]*(?:key|secret|token|password|passwd|credential)'
                 r'[A-Za-z0-9_-]*)"\s*:\s*")[^"]*',
                 lambda m: m.group(1) + REDACTED, out, flags=re.I)
    return out


def self_gate(rendered):
    """自门禁：对**已经渲染好**的文本再查一遍，证明防线不是靠人记得别打印。"""
    hits = []
    for name, rule in GATE_RULES:
        for m in rule.finditer(rendered or ""):
            hits.append({"rule": name, "sample": redact(m.group(0))})
    return hits


def is_ignored(path):
    for reason, rx in NOISE:
        if rx.search(path):
            return reason
    return None


def is_credential_file(path):
    base = os.path.basename(path)
    return bool(CREDENTIAL_NAME_RE.search(base))


def read_lines(path, max_bytes):
    try:
        if os.path.getsize(path) > max_bytes:
            return None
        with open(path, "r", encoding="utf-8", errors="strict") as fh:
            return fh.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return None


def providers_declared(data):
    if isinstance(data, dict):
        prov = data.get("providers")
        if isinstance(prov, dict):
            return set(prov)
        if isinstance(prov, list):
            out = set()
            for item in prov:
                if isinstance(item, dict):
                    out |= {k for k in item if isinstance(k, str)}
            return out
    return set()


def models_mode(data, lines):
    if isinstance(data, dict):
        models = data.get("models")
        if isinstance(models, dict) and isinstance(models.get("mode"), str):
            return models["mode"].strip().lower()
        if isinstance(data.get("mode"), str):
            return data["mode"].strip().lower()
    for line in lines or ():
        m = MODE_RE.search(line)
        if m:
            return m.group(1).strip().lower()
    return None


def parse_structured(path):
    if not yaml and path.endswith((".yaml", ".yml")):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        if path.endswith(".json"):
            return json.loads(text)
        return yaml.safe_load(text) if path.endswith((".yaml", ".yml")) else None
    except Exception:
        return None


def catalog_lookup(provider, catalogs):
    """内置 provider 表反查：返回 {env_vars, source} 或 None（缺证据 ≠ 坏）。"""
    for path, table in catalogs:
        if provider in table:
            return {"env_vars": sorted(table[provider]), "source": path}
    return None


# 真机文件名带短横（provider-env-vars-B-QpGHAE.mjs）；漏掉 `-` 会让内置表**静默**为空，
# 于是所有 merge 语义下的路由都退化成 missing=provider_catalog（2026-11-05 真机首跑踩到）
CATALOG_FILE_RE = re.compile(r"provider-env-vars-[A-Za-z0-9_-]+\.(mjs|js)$")
NVM_NODE_ROOT = ".nvm/versions/node"
NODE_MODULES_ROOTS = (".local/lib/node_modules", "lib/node_modules",
                      ".npm-global/lib/node_modules")


def _subdirs(path):
    try:
        return sorted(os.path.join(path, e) for e in os.listdir(path)
                      if os.path.isdir(os.path.join(path, e)))
    except OSError:
        return []


def catalog_dirs(home):
    """已安装 CLI 的 dist 目录候选：按已知安装布局点名，不做通配遍历。

    两种方式都会**静默**给出空证据集，而空证据集看起来像「查过、不存在」：
    `glob` 不进点目录（`.nvm`、`.hermes`），walk 又被 vendored 噪声规则剪掉
    `node_modules`。所以这里显式列出 node/<ver>/lib/node_modules/<pkg>/dist。
    """
    out = []
    for ver in _subdirs(os.path.join(home, NVM_NODE_ROOT)):
        for pkg in _subdirs(os.path.join(ver, "lib/node_modules")):
            if os.path.isdir(os.path.join(pkg, "dist")):
                out.append(os.path.join(pkg, "dist"))
    for root in NODE_MODULES_ROOTS:
        for pkg in _subdirs(os.path.join(home, root)):
            if os.path.isdir(os.path.join(pkg, "dist")):
                out.append(os.path.join(pkg, "dist"))
    return list(dict.fromkeys(out))


def load_catalogs(home, extra_paths):
    dirs = catalog_dirs(home)
    paths = []
    for extra in extra_paths:
        p = os.path.abspath(os.path.expanduser(extra))
        if os.path.isfile(p):
            paths.append(p)
        elif os.path.isdir(p):
            dirs.append(p)
    for d in dirs:
        for dirpath, _dirnames, filenames in os.walk(d):
            for fn in filenames:
                if CATALOG_FILE_RE.search(fn):
                    paths.append(os.path.join(dirpath, fn))
    out = []
    for path in dict.fromkeys(paths):
        lines = read_lines(path, 2 * 1024 * 1024)
        if lines is None:
            continue
        table = {}
        for line in lines:
            m = re.search(r"""["']([A-Za-z0-9._-]+)["']\s*:\s*\[([^\]]*)\]""", line)
            if m:
                vars_ = re.findall(r"""["']([A-Za-z0-9_]+)["']""", m.group(2))
                table.setdefault(m.group(1), set()).update(vars_)
        if table:
            out.append((rel(home, path), {k: v for k, v in table.items()}))
    return out


def collect_credential_vars(roots, home, max_bytes):
    """Pre-pass: gather *active* credential variable names across every root.

    判定一条路由是否「有凭据支撑」必须看到全表的证据。单遍扫描时路由文件可能排在
    导出该环境变量的脚本前面（.openclaw/openclaw.json 在 .openclaw/scripts/ 之前），
    于是证据在判定时还不存在 ⇒ 好路由被降级成 unknown。这里只取变量名，不取值。
    """
    names = set()
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames
                           if not is_ignored(os.path.join(dirpath, d) + "/")]
            for fn in filenames:
                path = os.path.join(dirpath, fn)
                rpath = rel(home, path) if path.startswith(home + os.sep) else path
                if is_ignored(rpath) or not is_credential_file(path):
                    continue
                for line in read_lines(path, max_bytes) or []:
                    m = ASSIGN_RE.search(line)
                    if m and not line.lstrip().startswith(("#", "//")):
                        names.add(m.group(1))
    return names


APP_MODE_FILES = {
    ".openclaw": ("openclaw.json", "config/model-fallback.json"),
    ".hermes": ("config.yaml", "config.yml"),
    ".codex": ("config.toml",),
    ".claude": ("settings.json",),
    ".qoder-cn": ("settings.json",),
}


def app_modes(home):
    """按 app 根取一次 `models.mode`，给**同根**里没有自声明 mode 的路由文件兜底。

    `model-priority.json` 这类旁路文件不重复声明 mode；对着它找 mode 只会得到
    `missing=models_mode`，然后整片路由判成 unknown —— 那是工具在给自己制造噪声。
    """
    out = {}
    for seg, names in APP_MODE_FILES.items():
        for fn in names:
            path = os.path.join(home, seg, fn)
            if not os.path.isfile(path):
                continue
            lines = read_lines(path, 2 * 1024 * 1024)
            mode = models_mode(parse_structured(path), lines)
            if mode:
                out[seg] = (mode, rel(home, path))
                break
    return out


def app_provider_decls(home):
    """同根主配置的 `providers` 声明集，给旁路文件兜底（证据里写明来源文件）。

    与 mode 继承同一类缺陷：`model-priority.json` 不重复声明 providers，于是每一条
    `bailian/*` 都只能报 missing，看起来像「查不出好坏」，而答案就在 openclaw.json 里。
    """
    out = {}
    for seg, names in APP_MODE_FILES.items():
        for fn in names:
            path = os.path.join(home, seg, fn)
            if not os.path.isfile(path):
                continue
            prov = providers_declared(parse_structured(path))
            if prov:
                out[seg] = (prov, rel(home, path))
                break
    return out


def classify_and_collect(root, home, channels, args, credential_vars):
    max_bytes = args.max_file_kb * 1024
    chan_rx = re.compile("|".join(channels), re.I)
    surfaces = {k: [] for k in ("route", "alias", "credential", "generator", "record")}
    ignored = []
    refs = {}

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if not is_ignored(os.path.join(dirpath, d) + "/")]
        for fn in filenames:
            path = os.path.join(dirpath, fn)
            rpath = rel(home, path) if path.startswith(home + os.sep) else path
            reason = is_ignored(rpath)
            if reason:
                if os.path.splitext(fn)[1].lower() in CONFIG_EXT + RECORD_EXT + SCRIPT_EXT:
                    lines = read_lines(path, max_bytes)
                    if lines is not None:
                        mentions = sum(1 for line in lines if chan_rx.search(line))
                        if mentions:
                            ignored.append({"path": rpath, "reason": reason,
                                            "mentions": mentions})
                continue
            ext = os.path.splitext(fn)[1].lower()
            credential = is_credential_file(path)
            if not credential and ext not in CONFIG_EXT + SCRIPT_EXT + RECORD_EXT:
                continue
            lines = read_lines(path, max_bytes)
            if lines is None or not chan_rx.search("\n".join(lines)):
                continue

            if credential:
                for num, line in enumerate(lines, 1):
                    m = ASSIGN_RE.search(line)
                    if not m:
                        continue
                    state = "disabled" if line.lstrip().startswith(("#", "//")) else "active"
                    if state == "active":
                        # 证据用：provider 映射的环境变量名常常不等于通道关键词
                        # （minimax-cn → MINIMAX_API_KEY），所以全集收，只按关键词报。
                        credential_vars.add(m.group(1))
                    if not chan_rx.search(m.group(1)):
                        continue
                    surfaces["credential"].append(
                        {"path": rpath, "line": num,
                         "variable": m.group(1), "state": state})
                continue

            if ext in RECORD_EXT:
                for num, line in enumerate(lines, 1):
                    if chan_rx.search(line):
                        surfaces["record"].append({"path": rpath, "line": num})
                continue

            if ext in SCRIPT_EXT:
                # 生成器判定是**文件级**的：写配置的动作和模板里的档名常常不在同一行。
                # 但「同文件里既有写动作又有关键词」不够 —— 真机首跑把巡检脚本里
                # 「注释掉已摘除的档名 + cat 一份报告」也算成了 ghost writer。判据收紧为
                # 同时成立：写入目标**像配置文件**，且关键词出现在**代码行**（非注释/表格）。
                writes = []
                mentions = []
                for num, line in enumerate(lines, 1):
                    for name, rx in WRITE_RES:
                        m = rx.search(line)
                        if m:
                            target = m.group(1) if m.groups() else None
                            writes.append({"line": num, "pattern": name,
                                           "writes": redact(target) if target else None,
                                           "configish": bool(
                                               target and CONFIG_TARGET_RE.search(target))})
                            break
                    if chan_rx.search(line):
                        mentions.append((num, line))
                code_mentions = [(n, l) for n, l in mentions
                                 if not COMMENT_RE.match(l.strip())]
                config_writes = [w for w in writes if w["configish"]]
                if config_writes and code_mentions:
                    for num, line in code_mentions:
                        nearest = min(config_writes, key=lambda w: abs(w["line"] - num))
                        surfaces["generator"].append(
                            {"path": rpath, "line": num, "token": redact(line.strip())[:160],
                             "pattern": nearest["pattern"],
                             "write_line": nearest["line"],
                             "writes": nearest["writes"]})
                elif mentions:
                    num, line = mentions[0]
                    if code_mentions and writes:
                        note = "write-target-not-config"
                    elif code_mentions:
                        note = "no-write-site"
                    else:
                        note = "comment-only"
                    surfaces["record"].append({"path": rpath, "line": num, "note": note})
                continue

            # 配置面：路由 / 别名
            data = parse_structured(path)
            declared = providers_declared(data)
            declared_source = rpath
            if not declared:
                inh = args.app_providers.get(rpath.split(os.sep, 1)[0])
                if inh:
                    declared, declared_source = inh
            mode = models_mode(data, lines)
            mode_source = rpath
            if mode is None:
                fallback = args.app_modes.get(rpath.split(os.sep, 1)[0])
                if fallback:
                    mode, mode_source = fallback
            in_alias_block = False
            for num, line in enumerate(lines, 1):
                stripped = line.strip()
                if ALIAS_KEY_RE.search(stripped):
                    in_alias_block = True
                elif stripped and not stripped.startswith(("#", "-", '"', "'")) \
                        and not line[:1].isspace():
                    in_alias_block = False
                if not chan_rx.search(line):
                    continue
                if COMMENT_RE.match(stripped) or ANNOTATION_KEY_RE.match(stripped):
                    # 配置里的注释行不是路由：把它算成 route 会让人去「修」一条已经
                    # 停用的留痕（真机首跑把 `fallback_providers:` 下面那行 `# kimi/kimi31`
                    # 判成了 unknown 路由）。留痕进记录面，判决面保持干净。
                    surfaces["record"].append(
                        {"path": rpath, "line": num, "token": redact(stripped)[:160],
                         "note": "disabled-comment-in-config"})
                    continue
                if in_alias_block:
                    for tok in set(CHANNEL_WORD.findall(stripped.lstrip("- ").strip())):
                        if chan_rx.search(tok):
                            surfaces["alias"].append(
                                {"path": rpath, "line": num, "token": redact(tok)})
                found = False
                for m in REF_RE.finditer(line):
                    provider, model = m.group(1), m.group(2)
                    if not (chan_rx.search(provider) or chan_rx.search(model)):
                        continue
                    found = True
                    key = (provider, model, rpath)
                    entry = refs.get(key)
                    if entry is None:
                        entry = {
                            "path": rpath, "line": num, "provider": provider,
                            "model": model, "ref": redact(m.group(0)),
                            "evidence": {}, "missing_evidence": [],
                        }
                        refs[key] = entry
                        surfaces["route"].append(entry)
                    if provider in declared:
                        entry["verdict"] = "valid"
                        entry["evidence"]["declared_in_providers"] = True
                        if declared_source != rpath:
                            entry["evidence"]["provider_source"] = declared_source
                        continue
                    cat = catalog_lookup(provider, args.catalogs)
                    if mode is None:
                        entry["verdict"] = "unknown"
                        entry["missing_evidence"].append("models_mode")
                    elif mode in MERGE_MODES:
                        if cat is None:
                            entry["verdict"] = "unknown"
                            entry["missing_evidence"].append("provider_catalog")
                        elif not (set(cat["env_vars"]) & credential_vars):
                            entry["verdict"] = "unknown"
                            entry["evidence"]["models_mode"] = mode
                            entry["evidence"]["catalog_source"] = cat["source"]
                            entry["missing_evidence"].append(
                                "credential_export:" + ",".join(sorted(cat["env_vars"])))
                        else:
                            entry["verdict"] = "valid"
                            entry["evidence"]["models_mode"] = mode
                            entry["evidence"]["catalog_source"] = cat["source"]
                            entry["evidence"]["catalog_env_var"] = ",".join(
                                sorted(set(cat["env_vars"]) & credential_vars))
                        if mode_source != rpath:
                            entry["evidence"]["mode_source"] = mode_source
                    elif mode in ALLOWLIST_MODES:
                        if cat is not None and provider in _catalog_providers(
                                args.catalogs):
                            entry["verdict"] = "unknown"
                            entry["missing_evidence"].append("provider_not_declared")
                        else:
                            entry["verdict"] = "dangling"
                            entry["evidence"]["models_mode"] = mode
                            entry["evidence"]["catalog_checked"] = True
                    else:
                        entry["verdict"] = "unknown"
                        entry["missing_evidence"].append("models_mode:" + mode)
                if not found and mode is not None and declared and chan_rx.search(line):
                    surfaces["route"].append(
                        {"path": rpath, "line": num, "ref": None,
                         "provider": None, "model": None,
                         "token": redact(line.strip())[:160],
                         "verdict": "unknown",
                         "evidence": {"models_mode": mode},
                         "missing_evidence": ["provider/model 形态未识别"]})
    for e in surfaces["route"]:
        if e.get("missing_evidence"):
            e["missing_evidence"] = list(dict.fromkeys(e["missing_evidence"]))
    return surfaces, ignored, refs


def _catalog_providers(catalogs):
    out = set()
    for _path, table in catalogs:
        out |= set(table)
    return out


def render(surfaces, ignored, channels, home, disable):
    lines = ["CONFIG_SURFACE_AUDIT home=%s channels=%s"
             % (redact(home), ",".join(channels))]
    for name in ("route", "alias", "credential", "generator", "record"):
        entries = surfaces[name]
        lines.append("== %s (%d) ==" % (name, len(entries)))
        for e in entries:
            parts = ["%s:%s" % (e.get("path"), e.get("line"))]
            if e.get("ref"):
                parts.append("ref=%s" % e["ref"])
                parts.append("verdict=%s" % e.get("verdict"))
                if e.get("evidence"):
                    parts.append("evidence=%s" % ",".join(
                        "%s=%s" % (k, v) for k, v in sorted(e["evidence"].items())))
                if e.get("missing_evidence"):
                    parts.append("missing=%s" % ",".join(e["missing_evidence"]))
            for k in ("variable", "state", "token", "pattern", "writes", "note"):
                if e.get(k):
                    parts.append("%s=%s" % (k, e[k]))
            lines.append("  " + "  ".join(parts))
    if ignored:
        lines.append("== ignored (%d) ==" % len(ignored))
        for e in ignored[:20]:
            lines.append("  %s  reason=%s" % (e["path"], e["reason"]))
    verdicts = {}
    for e in surfaces["route"]:
        if e.get("ref"):
            verdicts[e["verdict"] if e.get("verdict") else "unknown"] = \
                verdicts.get(e["verdict"] if e.get("verdict") else "unknown", 0) + 1
    lines.append("route_verdicts " + " ".join(
        "%s=%d" % kv for kv in sorted(verdicts.items())))
    if disable:
        lines.append("== suggested disable actions (PRINT ONLY, nothing written) ==")
        for e in surfaces["credential"]:
            if e["state"] == "active":
                lines.append("  建议：%s:%d 变量 %s → 注释停用并先落 *.bak-<日期>，"
                             "权限复核 600（值不在本工具输出内，故不打印）"
                             % (e["path"], e["line"], e["variable"]))
        for e in surfaces["generator"]:
            lines.append("  建议：%s:%d 生成器命中 pattern=%s，摘除该档必须同时改模板，"
                         "否则下一次运行会把它写回来"
                         % (e["path"], e["line"], e.get("pattern")))
        if not surfaces["credential"] and not surfaces["generator"]:
            lines.append("  无停用动作可建议（凭据面与生成器面均无命中）")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="按 R11 五个配置面盘点某条模型通道的引用；输出只含路径/行号/名字。")
    ap.add_argument("--channel", action="append", default=[],
                    help="通道关键词（可重复），如 kimi、moonshot、minimax-cn")
    ap.add_argument("--home", default=os.path.expanduser("~"),
                    help="被审计的 home 根（默认当前用户 home）")
    ap.add_argument("--root", action="append", default=[],
                    help="额外扫描目录（可重复，仍受噪声排除约束）")
    ap.add_argument("--catalog", action="append", default=[],
                    help="内置 provider 表 glob（可重复，默认 <home>/**/provider-env-vars-*.mjs）")
    ap.add_argument("--json", action="store_true", dest="as_json")
    ap.add_argument("--out", help="把报告落盘（同样过脱敏与自门禁）")
    ap.add_argument("--disable", action="store_true",
                    help="只打印建议的停用动作，本工具不写任何文件")
    ap.add_argument("--max-file-kb", type=int, default=512)
    ap.add_argument("--surface", action="append", default=[],
                    help="只看指定面（route/alias/credential/generator/record）")
    args = ap.parse_args(argv)

    if not args.channel:
        ap.error("至少要一个 --channel")
    home = os.path.abspath(os.path.expanduser(args.home))
    if not os.path.isdir(home):
        print("AUDIT_HOME_NOT_FOUND %s" % redact(home), file=sys.stderr)
        return 3
    args.catalogs = load_catalogs(home, args.catalog)
    args.app_modes = app_modes(home)
    args.app_providers = app_provider_decls(home)
    for extra in args.root:
        root = os.path.abspath(os.path.expanduser(extra))
        if not os.path.isdir(root):
            print("AUDIT_ROOT_NOT_FOUND %s" % redact(root), file=sys.stderr)
            return 3
        args.catalogs += load_catalogs(root, args.catalog)

    # 范围是本卡的硬约束：默认只走「已知配置面」，绝不做整片 home 递归
    roots = [os.path.join(home, sub) for sub in SCAN_SUBPATHS
             if os.path.isdir(os.path.join(home, sub))]
    roots += [os.path.abspath(os.path.expanduser(r)) for r in args.root]
    if not roots:
        roots = [home]

    surfaces = {k: [] for k in SURFACE_ORDER}
    ignored = []
    seen = set()
    credential_vars = collect_credential_vars(roots, home, args.max_file_kb * 1024)
    for root in roots:
        s_r, i_r, _ = classify_and_collect(root, home, args.channel, args,
                                           credential_vars)
        for name, entries in s_r.items():
            for e in entries:
                key = (name, json.dumps(e, sort_keys=True, ensure_ascii=False))
                if key in seen:
                    continue
                seen.add(key)
                surfaces[name].append(e)
        for e in i_r:
            if (e["path"], e["reason"]) not in seen:
                seen.add((e["path"], e["reason"]))
                ignored.append(e)
    if args.surface:
        for name in surfaces:
            if name not in args.surface:
                surfaces[name] = []

    if args.as_json:
        payload = {
            "home": redact(home),
            "channels": list(args.channel),
            "surfaces": [{"surface": k, "entries": v}
                         for k, v in surfaces.items()],
            "ignored": ignored,
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    else:
        text = render(surfaces, ignored, args.channel, home, args.disable)

    leaks = self_gate(text)
    if leaks:
        print("SELF_GATE_DENY 值差点离开工具，本次输出已丢弃：rules=%s"
              % ",".join(sorted({h["rule"] for h in leaks})), file=sys.stderr)
        return 4
    print(text)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
