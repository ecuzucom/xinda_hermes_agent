"""oagent 配置：路径、默认参数、脱敏规则、系统提示词。

数据布局（与 qoder-cn 事件流同构，便于 agentboard 直接采集）：
  ~/.oagent/sessions/<session_id>/meta.json|messages.jsonl     会话转录
  ~/.oagent/logs/sessions/<project_id>/<session_id>/segments/<run_id>.jsonl  遥测事件
  ~/.oagent/lessons/candidates/*.json                          反思产出的经验候选
  ~/.oagent/lessons/promoted.md                                已固化经验（注入系统提示词）

所有路径都在运行期由 Path.home() / OAGENT_HOME 推导，源码里不落任何本机绝对路径。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

HOME = str(Path.home())
OAGENT_HOME = os.environ.get("OAGENT_HOME", os.path.join(HOME, ".oagent"))
SESSIONS_DIR = os.path.join(OAGENT_HOME, "sessions")
LOGS_ROOT = os.path.join(OAGENT_HOME, "logs", "sessions")
LESSONS_DIR = os.path.join(OAGENT_HOME, "lessons")
PROMOTED_LESSONS = os.path.join(LESSONS_DIR, "promoted.md")
CONFIG_FILE = os.path.join(OAGENT_HOME, "config.json")

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
DEFAULT_MODEL = os.environ.get("OAGENT_MODEL", "qwen3.5:9b-64k")
DEFAULT_CTX = int(os.environ.get("OAGENT_CTX", "32768"))
DEFAULT_MAX_STEPS = int(os.environ.get("OAGENT_MAX_STEPS", "24"))
DEFAULT_MODE = os.environ.get("OAGENT_MODE", "ask")
DEFAULT_TEMP = float(os.environ.get("OAGENT_TEMP", "0.3"))
KEEP_ALIVE = os.environ.get("OAGENT_KEEP_ALIVE", "30m")
REQUEST_TIMEOUT_S = float(os.environ.get("OAGENT_REQUEST_TIMEOUT", "300"))
MAX_ATTEMPTS = int(os.environ.get("OAGENT_MAX_ATTEMPTS", "3"))
# 每个 turn 的总 deadline（秒）：模型重试退避与工具超时都受它约束，不能超过此预算。
DEFAULT_TASK_TIMEOUT_S = float(os.environ.get("OAGENT_TASK_TIMEOUT", "1800"))

VERSION = "0.1.0"
CLI_NAME = "oagent"

OUTPUT_CAP = 20000        # 单次工具输出注入上下文的最大字符数
READ_LINE_CAP = 2000      # read_file 单次最多返回行数
COMPACT_RATIO = 0.7       # prompt tokens 超过 num_ctx 该比例时触发上下文压缩
COMPACT_KEEP = 6          # 压缩时保留最近的消息条数

MODES = ("ask", "auto", "plan")

SYSTEM_PROMPT = """你是 oagent，一个运行在本地终端的自主任务执行代理，通过 Ollama 调用本地大模型。
你可以使用工具（shell、read_file、write_file、edit_file、list_dir、search）完成用户任务。

工作准则：
1. 先观察再动手：不确定文件内容时先 read_file / list_dir / search，再 write / edit。
2. edit_file 的 old_string 必须与文件内容逐字一致；失败时先重新读取文件。
3. shell 命令保持简单直接；长输出命令自带 head/grep 过滤，避免噪声。
4. 每一步都朝任务目标推进，不重复无效调用；同一命令失败两次就换思路并说明原因。
5. 完成任务后用简洁中文总结做了什么、结果如何；失败时如实报告卡点，不掩饰。
6. 危险操作（删除、覆盖、系统级修改）必须先说明意图再执行。
7. 回答保持简短，不复述工具输出原文，只提炼关键信息。"""


def project_slug(cwd):
    """与 qoder-cn 一致的项目目录 slug：家目录下的 proj → -home-<用户>-proj。"""
    return (cwd or HOME).replace("/", "-")


def load_user_config():
    """读取 ~/.oagent/config.json，返回覆盖默认值的 dict（文件缺失/损坏时静默用默认）。"""
    cfg = {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as fh:
            cfg = json.load(fh) or {}
    except Exception:
        cfg = {}
    return {
        "model": cfg.get("model") or DEFAULT_MODEL,
        "mode": cfg.get("mode") if cfg.get("mode") in MODES else DEFAULT_MODE,
        "max_steps": int(cfg.get("max_steps") or DEFAULT_MAX_STEPS),
        "ctx": int(cfg.get("ctx") or DEFAULT_CTX),
        "temperature": float(cfg.get("temperature") if cfg.get("temperature") is not None
                             else DEFAULT_TEMP),
        "host": cfg.get("host") or OLLAMA_HOST,
        "task_timeout": float(cfg.get("task_timeout") or DEFAULT_TASK_TIMEOUT_S),
        "prompt_profiles": dict(cfg.get("prompt_profiles") or {}),
    }


def prompt_profile_text(name, profiles):
    """按画像名取追加到系统提示词的策略文本。

    `default`/`general`/空名返回空串（不加额外策略）；命名画像返回其文本；
    未知名称硬失败——绝不静默回退到 default，避免任务以为用了 A 策略实际用了默认。
    """
    if name is None or name in ("", "default", "general"):
        return ""
    try:
        return profiles[name]
    except KeyError:
        raise ValueError(
            f"未知 prompt_profile: {name!r}（可用: default, general, "
            f"{sorted(profiles) if profiles else '无命名画像'}）") from None


def lessons_text(cap=4000):
    """已固化经验（注入系统提示词），控制体积避免挤占上下文。"""
    try:
        with open(PROMOTED_LESSONS, "r", encoding="utf-8") as fh:
            text = fh.read().strip()
    except Exception:
        return ""
    if not text:
        return ""
    if len(text) > cap:
        text = text[:cap] + "\n…(截断)"
    return "\n\n# 既往经验教训（自动沉淀，务必遵守）\n" + text


def write_promoted(text):
    """原子重建 promoted.md（唯一写入点）：先写临时文件再 replace，避免半截文件被读到。

    传入已批准经验拼好的正文（可为空串以清空）。审批闸门只允许从 SQLite 的 approved 行
    重建，绝不用 `+=` 追加——追加会让重复批准产生重复文本。
    """
    os.makedirs(LESSONS_DIR, exist_ok=True)
    tmp = PROMOTED_LESSONS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text or "")
    os.replace(tmp, PROMOTED_LESSONS)


# ── 脱敏（形态描述，不含任何真实样本）────────────────────────────────
# 遥测事件会把工具参数、shell 命令、模型报错写进 ~/.oagent/logs 下的 JSONL，
# 这些文本可能夹带凭据；落盘前统一按形态替换 —— 值永不进日志/看板。
SECRET_PATTERNS = (
    (re.compile(r"(?i)\bsk-[A-Za-z0-9_\-]{12,}\b"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{12,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(api[_-]?key|apikey|access[_-]?token|auth[_-]?token|"
                r"secret|client[_-]?secret|password|passwd|pwd)"
                r"(\s*[:=]\s*[^\s,;\"'\[}]{4,})"), r"\1=[REDACTED_CRED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}\b"),
     "[REDACTED_JWT]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED_GH]"),
    (re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:[^/\s:@]{3,}@"),
     "[REDACTED_URI_CRED]@"),
)


def mask(value):
    """掩码：只留前 2 个字符与长度，够定位形态，不够还原价值。"""
    text = "" if value is None else str(value)
    if not text:
        return ""
    head = text[:2] if len(text) >= 2 else text[:1]
    return f"{head}*** (len={len(text)})"


def redact(obj):
    """递归脱敏：字符串按 SECRET_PATTERNS 替换，dict/list 逐层处理，其它类型原样返回。"""
    if isinstance(obj, str):
        out = obj
        for pat, repl in SECRET_PATTERNS:
            out = pat.sub(repl, out)
        return out
    if isinstance(obj, dict):
        return {k: redact(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    return obj
