"""工具集与权限门禁。

工具：shell / read_file / write_file / edit_file / list_dir / search。
每个工具返回 (ok: bool, output: str, meta: dict)，meta 携带 exit_code、
output_chars 等遥测字段。

权限三级：
  plan  只读工具可用；shell/写文件一律拒绝
  ask   写操作与 shell 需人工确认（默认）
  auto  自动放行，但命中 ALWAYS_CONFIRM 的危险模式仍然强制人工确认
只读 shell 命令（READONLY_CMD 白名单前缀）在 ask 模式下免确认，**但命中
SENSITIVE_PATH（.ssh/.aws/.gnupg/.env/id_rsa/credentials/auth.json 等）的命令一律
判 dangerous**——只读不等于可以读凭据，这条优先于白名单。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time

from . import config

SHELL_TIMEOUT_S = int(os.environ.get("OAGENT_SHELL_TIMEOUT", "120"))

# 只读白名单：仅放行「不会修改系统状态」的前缀命令。可写解释器（sed -i/awk/xargs/tee/
# python3 -c/node -e 等）已移出——它们能落盘或执行任意代码，命中等同 mutating。
READONLY_CMD = re.compile(
    r"^\s*(ls|ll|cat|head|tail|less|more|wc|stat|file|find|locate|tree|pwd|"
    r"echo|printf|date|uname|hostname|whoami|id|env|printenv|which|whereis|type|"
    r"df|du|free|uptime|ps|top|htop|lsof|netstat|ss|ip|ping|dig|nslookup|"
    r"grep|egrep|fgrep|rg|ag|cut|sort|uniq|tr|diff|cmp|md5sum|sha256sum|"
    r"jq|yq|true|false|test|\[|history|alias|read|sleep|"
    r"git\s+(status|log|diff|show|branch|tag|remote|rev-parse|describe|blame|ls-files)|"
    r"pip\s+(list|show)|"
    r"python3?\s+--version|node\s+--version|"
    r"npm\s+(ls|list|outdated)|ollama\s+(list|ps|show)|"
    r"curl\s+(-s|--silent)?\s*http://(127\.0\.0\.1|localhost))\b")

# shell 组合/替换元字符：命中任意一条即视为「非简单只读命令」——重定向、管道、
# 命令串联、命令替换、反引号、变量展开、子 shell、换行都能绕过只读判定。
_SHELL_META = re.compile(r"[|;&<>`$()\n]")

ALWAYS_CONFIRM = [
    (re.compile(r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+)+(/|~|\$HOME)(\s|$|;)"), "递归删除根/家目录"),
    (re.compile(r"\brm\s+(-[a-zA-Z]*[rf][a-zA-Z]*\s+).*(\.ssh|\.aws|\.gnupg|\.env|credentials|\.qoder-cn|\.hermes|\.claude)"), "删除凭据/配置目录"),
    (re.compile(r"\b(mkfs|fdisk|parted|wipefs)\b"), "磁盘格式化/分区"),
    (re.compile(r"\bdd\b.*\bof=/dev/"), "dd 写块设备"),
    (re.compile(r"\b(shutdown|reboot|halt|poweroff|init\s+0|init\s+6)\b"), "关机/重启"),
    (re.compile(r":\(\)\s*\{.*\};\s*:"), "fork 炸弹"),
    (re.compile(r"\bgit\s+push\b.*(--force|-f)\b"), "强制推送"),
    (re.compile(r"\bgit\s+(reset\s+--hard|clean\s+-[a-z]*f)"), "丢弃未提交工作"),
    (re.compile(r"\bchmod\s+(-R\s+)?777\s+/"), "全盘 777"),
    (re.compile(r"(curl|wget)[^|;]*\|\s*(ba)?sh"), "管道执行远程脚本"),
    (re.compile(r">\s*/etc/(passwd|shadow|sudoers|fstab)"), "覆写系统关键文件"),
    (re.compile(r"\bcrontab\s+-r\b"), "清空 crontab"),
    (re.compile(r"\bkill(all)?\s+(-9\s+)?(-1|1)\b"), "杀系统进程"),
    (re.compile(r"\b(iptables|nft|ufw)\b.*(-F|flush|disable)"), "清空防火墙规则"),
    (re.compile(r"\bsystemctl\s+(stop|disable|mask)\b"), "停止/禁用系统服务"),
    (re.compile(r"\btruncate\s+.*\s(/|~|\$HOME)"), "截断关键路径"),
    (re.compile(r"\bmv\s+[^;]*\s/(dev/null|tmp)\s*$"), "mv 到设备/临时根"),
]

SENSITIVE_PATH = re.compile(
    r"(\.ssh/|\.aws/|\.gnupg/|/etc/shadow|/etc/sudoers|auth\.json|credentials|"
    r"\.env($|\.)|\.netrc|id_rsa|id_ed25519)")


def _schema(name, description, props, required):
    return {"type": "function",
            "function": {"name": name, "description": description,
                         "parameters": {"type": "object", "properties": props,
                                        "required": required}}}


TOOL_SCHEMAS = [
    _schema("shell", "在会话工作目录执行 shell 命令，返回 stdout+stderr 与退出码。"
                     "适合构建、测试、git、包管理、脚本等一切命令行操作。",
            {"command": {"type": "string", "description": "要执行的 shell 命令"},
             "timeout": {"type": "integer", "description": "超时秒数，默认 120"}},
            ["command"]),
    _schema("read_file", "读取文本文件内容（可指定起始行与行数）。",
            {"path": {"type": "string", "description": "文件路径（相对路径按会话工作目录解析）"},
             "offset": {"type": "integer", "description": "起始行号（从 1 开始），默认 1"},
             "limit": {"type": "integer", "description": "最多读取行数，默认 2000"}},
            ["path"]),
    _schema("write_file", "创建或整体覆写文件。写代码/报告/配置时使用；"
                          "修改已有文件优先用 edit_file。",
            {"path": {"type": "string", "description": "目标文件路径"},
             "content": {"type": "string", "description": "完整文件内容"}},
            ["path", "content"]),
    _schema("edit_file", "对已有文件做精确字符串替换。old_string 必须与文件内容逐字一致"
                         "（含缩进），且在文件中唯一（除非 replace_all=true）。",
            {"path": {"type": "string", "description": "目标文件路径"},
             "old_string": {"type": "string", "description": "要被替换的原文片段"},
             "new_string": {"type": "string", "description": "替换后的新片段"},
             "replace_all": {"type": "boolean", "description": "替换所有匹配，默认 false"}},
            ["path", "old_string", "new_string"]),
    _schema("list_dir", "列出目录内容（名称/类型/大小），recursive=true 时递归（上限 500 条）。",
            {"path": {"type": "string", "description": "目录路径，默认会话工作目录"},
             "recursive": {"type": "boolean", "description": "是否递归列出"}},
            []),
    _schema("search", "用 ripgrep（缺失时退化为 grep）在目录中搜索正则，返回 文件:行号:内容。",
            {"pattern": {"type": "string", "description": "正则表达式"},
             "path": {"type": "string", "description": "搜索根目录，默认会话工作目录"},
             "glob": {"type": "string", "description": "文件名过滤，如 *.py"}},
            ["pattern"]),
]

TOOL_NAMES = [t["function"]["name"] for t in TOOL_SCHEMAS]
READONLY_TOOLS = {"read_file", "list_dir", "search"}


def resolve_path(cwd, path):
    """把工作区相对/绝对路径解析为 realpath，并拒绝越出工作区。

    expanduser → 拼接 cwd → os.path.realpath（解符号链接、消解 ../）→ 与 realpath(cwd)
    做 commonpath 比较；任何解析到工作区之外的路径（含 ../ 与符号链接逃逸）抛
    PermissionError("path_outside_workspace")，由调用方收敛为拒绝事件。
    """
    p = os.path.expanduser(str(path or ""))
    if not os.path.isabs(p):
        p = os.path.join(str(cwd or "."), p)
    real = os.path.realpath(p)
    root = os.path.realpath(str(cwd or "."))
    try:
        common = os.path.commonpath([root, real])
    except ValueError:  # 跨盘符/无公共前缀 → 一定越界
        raise PermissionError(f"path_outside_workspace: {path}")
    if common != root:
        raise PermissionError(f"path_outside_workspace: {path}")
    return real


def is_simple_readonly_shell(command):
    """判断是否「单条、只读、无组合」的 shell 命令。

    命中任何 shell 组合/替换元字符（| ; & > < 反引号 $ ( ) 换行）直接判 False；否则取
    整条命令匹配收紧后的只读白名单。重定向、管道、命令替换等一律拒绝免确认。
    """
    cmd = str(command or "")
    if _SHELL_META.search(cmd):
        return False
    stripped = cmd.strip()
    if not stripped:
        return False
    return bool(READONLY_CMD.match(stripped))


def _outside_workspace(cwd, path):
    """路径是否解析到工作区之外（供 classify 只读判定）。"""
    try:
        resolve_path(cwd, path)
        return False
    except PermissionError:
        return True


def _guard_path(cwd, path):
    """handler 层路径守卫：返回 (True, realpath) 或 (False, 拒绝文案)。"""
    try:
        return True, resolve_path(cwd, path)
    except PermissionError:
        return False, (f"路径越界：{path!r} 解析到工作区之外，已拒绝"
                       f"（仅允许在当前工作区内读写）。")


def _cap(text):
    if text is None:
        return ""
    if len(text) <= config.OUTPUT_CAP:
        return text
    head = text[: config.OUTPUT_CAP * 3 // 4]
    tail = text[-config.OUTPUT_CAP // 4:]
    return f"{head}\n…[中间省略 {len(text) - config.OUTPUT_CAP} 字符]…\n{tail}"


# ---- 工具实现：全部返回 (ok, output, meta) ----------------------------------
def tool_shell(args, cwd):
    cmd = str(args.get("command") or "").strip()
    if not cmd:
        return False, "command 为空", {"exit_code": None}
    timeout = min(int(args.get("timeout") or SHELL_TIMEOUT_S), 600)
    try:
        p = subprocess.run(["bash", "-c", cmd], cwd=cwd, capture_output=True,
                           text=True, timeout=timeout,
                           errors="replace")
        out = (p.stdout or "") + (("\n[stderr]\n" + p.stderr) if p.stderr else "")
        meta = {"exit_code": p.returncode, "output_bytes": len(out)}
        return p.returncode == 0, _cap(out.strip()) or f"(无输出, exit={p.returncode})", meta
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes)
               else (e.stdout or ""))
        meta = {"exit_code": None, "aborted": 1, "output_bytes": len(out)}
        return False, _cap(f"[超时 {timeout}s 已终止] {out}".strip()), meta
    except Exception as e:
        return False, f"shell 执行异常: {type(e).__name__}: {e}", {"exit_code": None}


def tool_read_file(args, cwd):
    okk, path = _guard_path(cwd, args.get("path"))
    if not okk:
        return False, path, {}
    if not os.path.isfile(path):
        return False, f"文件不存在: {path}", {}
    offset = max(int(args.get("offset") or 1), 1)
    limit = min(int(args.get("limit") or config.READ_LINE_CAP), config.READ_LINE_CAP)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = []
            for i, line in enumerate(fh, 1):
                if i < offset:
                    continue
                if i >= offset + limit:
                    lines.append(f"…[已达 {limit} 行上限，文件未读完]")
                    break
                lines.append(f"{i}\t{line.rstrip()}")
        return True, _cap("\n".join(lines)) or "(空文件)", {"output_bytes": os.path.getsize(path)}
    except Exception as e:
        return False, f"读取失败: {type(e).__name__}: {e}", {}


def tool_write_file(args, cwd):
    okk, path = _guard_path(cwd, args.get("path"))
    if not okk:
        return False, path, {}
    content = str(args.get("content") or "")
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        existed = os.path.exists(path)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        verb = "覆写" if existed else "创建"
        return True, f"已{verb} {path}（{len(content)} 字符）", {"output_bytes": len(content)}
    except Exception as e:
        return False, f"写入失败: {type(e).__name__}: {e}", {}


def tool_edit_file(args, cwd):
    okk, path = _guard_path(cwd, args.get("path"))
    if not okk:
        return False, path, {}
    old = str(args.get("old_string") or "")
    new = str(args.get("new_string") or "")
    replace_all = bool(args.get("replace_all"))
    if not os.path.isfile(path):
        return False, f"文件不存在: {path}（edit_file 只能改已有文件）", {}
    if old == new:
        return False, "old_string 与 new_string 相同，无需修改", {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        n = text.count(old)
        if n == 0:
            return False, ("old_string 未在文件中找到。请先 read_file 获取逐字原文"
                           "（含缩进/换行）后重试。"), {}
        if n > 1 and not replace_all:
            return False, f"old_string 在文件中出现 {n} 次，不唯一。请扩大上下文使其唯一，" \
                          f"或设置 replace_all=true。", {}
        text = text.replace(old, new) if replace_all else text.replace(old, new, 1)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return True, f"已修改 {path}（替换 {n if replace_all else 1} 处）", {}
    except Exception as e:
        return False, f"编辑失败: {type(e).__name__}: {e}", {}


def tool_list_dir(args, cwd):
    okk, path = _guard_path(cwd, args.get("path") or ".")
    if not okk:
        return False, path, {}
    recursive = bool(args.get("recursive"))
    if not os.path.isdir(path):
        return False, f"目录不存在: {path}", {}
    rows, cap = [], 500
    try:
        if recursive:
            for root, dirs, files in os.walk(path):
                dirs.sort()
                rel = os.path.relpath(root, path)
                for d in dirs:
                    rows.append(f"{os.path.join(rel, d)}/")
                for f in sorted(files):
                    fp = os.path.join(root, f)
                    try:
                        sz = os.path.getsize(fp)
                    except OSError:
                        sz = -1
                    rows.append(f"{os.path.join(rel, f)}\t{sz}")
                if len(rows) >= cap:
                    rows.append(f"…[已达 {cap} 条上限]")
                    break
        else:
            for name in sorted(os.listdir(path)):
                fp = os.path.join(path, name)
                if os.path.isdir(fp):
                    rows.append(f"{name}/")
                else:
                    try:
                        sz = os.path.getsize(fp)
                    except OSError:
                        sz = -1
                    rows.append(f"{name}\t{sz}")
                if len(rows) >= cap:
                    rows.append(f"…[已达 {cap} 条上限]")
                    break
        return True, _cap("\n".join(rows)) or "(空目录)", {}
    except Exception as e:
        return False, f"列目录失败: {type(e).__name__}: {e}", {}


def tool_search(args, cwd):
    pattern = str(args.get("pattern") or "")
    if not pattern:
        return False, "pattern 为空", {}
    okk, path = _guard_path(cwd, args.get("path") or ".")
    if not okk:
        return False, path, {}
    glob_ = args.get("glob")
    t0 = time.time()
    try:
        if shutil.which("rg"):
            cmd = ["rg", "-n", "--max-count", "5", "--max-filesize", "1M",
                   "--color", "never", "-e", pattern]
            if glob_:
                cmd += ["-g", str(glob_)]
            cmd.append(path)
        else:
            cmd = ["grep", "-rnE", "--color=never", pattern, path]
            if glob_:
                cmd = ["grep", "-rnE", "--include", str(glob_), "--color=never", pattern, path]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60, errors="replace")
        out = (p.stdout or "").strip()
        if p.returncode == 1 and not out:
            return True, "(无匹配)", {}
        if p.returncode >= 2:
            return False, _cap((p.stderr or out or "搜索失败").strip()), {}
        n = out.count("\n") + 1
        return True, _cap(out) + (f"\n[{n} 条匹配, {time.time()-t0:.1f}s]" if n else ""), {}
    except subprocess.TimeoutExpired:
        return False, "[搜索超时 60s]", {"aborted": 1}
    except Exception as e:
        return False, f"搜索失败: {type(e).__name__}: {e}", {}


HANDLERS = {
    "shell": tool_shell,
    "read_file": tool_read_file,
    "write_file": tool_write_file,
    "edit_file": tool_edit_file,
    "list_dir": tool_list_dir,
    "search": tool_search,
}


# ---- 权限门禁 ----------------------------------------------------------------
def classify(tool, args, cwd):
    """返回 (risk, reason)：risk ∈ {safe, mutating, dangerous}。"""
    if tool in READONLY_TOOLS:
        target = str(args.get("path") or "")
        if SENSITIVE_PATH.search(target):
            return "dangerous", f"目标涉及敏感路径: {target}"
        # 只读工具也不能越出工作区：符号链接/../ 逃逸到区外一律判 dangerous。
        if target and _outside_workspace(cwd, target):
            return "dangerous", f"路径越界（读在工作区之外）: {target}"
        return "safe", ""
    if tool == "shell":
        cmd = str(args.get("command") or "")
        for pat, label in ALWAYS_CONFIRM:
            if pat.search(cmd):
                return "dangerous", label
        # 敏感路径必须先于只读白名单：`cat ~/.ssh/id_rsa` 的 `cat` 命中白名单，
        # 若先判只读就会在 ask/auto 模式下静默放行，把私钥读进会话上下文。
        if SENSITIVE_PATH.search(cmd):
            return "dangerous", "命令涉及敏感凭据路径"
        # 只读免确认仅限「单条、无组合」命令：重定向/管道/命令替换一律降级。
        if is_simple_readonly_shell(cmd):
            return "safe", "只读命令"
        return "mutating", "shell 命令可能修改系统状态"
    if tool in ("write_file", "edit_file"):
        target = str(args.get("path") or "")
        if SENSITIVE_PATH.search(target):
            return "dangerous", f"写入敏感路径: {target}"
        if _outside_workspace(cwd, target):
            return "dangerous", f"路径越界（写在工作区之外）: {target}"
        return "mutating", "文件写操作"
    return "mutating", "未知工具"


def decide(tool, args, cwd, mode):
    """按权限模式给出初始决策。
    返回 (decision, source, ask_message)：
      decision ∈ {allow, deny, confirm}；source ∈ {policy, None}
    """
    risk, reason = classify(tool, args, cwd)
    if mode == "plan":
        if tool in READONLY_TOOLS and risk == "safe":
            return "allow", "policy", ""
        return "deny", "policy", f"plan 模式禁止 {tool}（{reason}）"
    if risk == "dangerous":
        return "confirm", None, f"危险操作[{reason}]: {tool} {_brief(tool, args)}"
    if mode == "auto":
        return "allow", "policy", ""
    # ask 模式（含 --yolo 之外的任何未知模式名：一律按最保守的 ask 处理）
    if risk == "safe":
        return "allow", "policy", ""
    return "confirm", None, f"{tool}: {_brief(tool, args)}"


def _brief(tool, args):
    if tool == "shell":
        return str(args.get("command") or "")[:300]
    if tool in ("write_file", "edit_file"):
        return str(args.get("path") or "")
    return str(args)[:200]
