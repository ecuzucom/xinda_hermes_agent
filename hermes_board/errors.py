"""错误归因：全仓唯一真源（derive / states / issues / experience 共用）。

为什么单独一层
    合并前有两份归因规则：`derive._classify_error`（5 类）与问题层的规则表
    （另 11 类），口径漂移导致「同一条 429 在任务上叫 rate_limited、在问题里叫
    quota_limited」。归因只写一遍，任务状态、模型请求、问题条目才可比。

规则顺序即优先级，命中第一条即返回：
    1. 模型侧硬信号（配额 / 认证 / 模型不可用 / 上下文超限）——最确定，先定性；
    2. 传输与响应形态（超时 / 网络 / 空响应 / 坏响应 / 截断）；
    3. 环境与执行面（安全拦截 / 工具被拒 / 路径 / 依赖 / 显存）——最易被泛化词误命中，
       所以放最后，且 security_block 必须先于 tool_denied（见下方注释）。
"""
from __future__ import annotations

import re

# (归因名, 命中规则)。名字同时是 tasks.error_type 与 model_calls.error_type 的取值。
ERROR_KINDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("quota_limited", re.compile(
        r"429|rate.?limit|too many requests|insufficient_quota|"
        r"quota[_ ]?(exhausted|limited)|over.{0,8}usage|usage limit|credit usage|"
        r"daily usage|overloaded", re.I)),
    ("auth_failed", re.compile(
        r"\b40[13]\b|unauthorized|forbidden|invalid.?api.?key|authentication|"
        r"token.{0,12}(expired|invalid)", re.I)),
    ("model_unavailable", re.compile(
        r"model.{0,20}(not found|not installed|unavailable)|no such model|503|"
        r"service unavailable|bad gateway", re.I)),
    ("context_overflow", re.compile(
        r"context.{0,12}(length|window|overflow)|too many tokens|maximum context|"
        r"pre.?tokens|prompt is too long", re.I)),
    ("timeout", re.compile(
        r"timeout|timed out|ETIMEDOUT|408|deadline exceeded|first payload|"
        r"socket hang ?up|ECONNRESET", re.I)),
    ("transport_error", re.compile(
        r"NetworkAttemptError|ModelTransportError|ECONNREFUSED|connection refused|"
        r"connection reset|dial tcp|network|fetch failed", re.I)),
    ("empty_response", re.compile(
        r"EmptyAssistantCompletion|empty.{0,12}(response|body)|"
        r"is_empty_response_body", re.I)),
    ("bad_response", re.compile(
        r"BAD_REQUEST|400|invalid request|json.?decode|unexpected.{0,8}(key|token)|"
        r"error decoding", re.I)),
    ("truncated_output", re.compile(
        r"max_tokens|finish_reason.{0,8}length|truncat", re.I)),
    # 安全拦截必须排在 tool_denied 之前：sandbox / 只读文件系统是**环境策略**拒绝，
    # 与用户手动 deny 一次工具调用不是一类；顺序颠倒会把环境缺陷误判成人工干预，
    # 进而让「等待人工确认」的统计虚高。
    ("security_block", re.compile(
        r"Security: Blocked|sandbox|untrusted folder|Operation not permitted|"
        r"read-only file system", re.I)),
    ("tool_denied", re.compile(
        r"denied|permission|not allowed|blocked", re.I)),
    ("path_error", re.compile(
        r"ENOENT|no such file|not found:|File does not exist|"
        r"filename not specified|absolute path", re.I)),
    ("missing_dependency", re.compile(
        r"command not found|ModuleNotFoundError|No module named|cannot find symbol|"
        r"Could not resolve dependencies|BUILD FAILURE", re.I)),
    ("gpu_oom", re.compile(
        r"out of memory|OOM|CUDA error|ggml_cuda|failed to allocate|"
        r"insufficient memory|显存", re.I)),
    # —— oagent 九态执行链显式写入的归因（优先按字面量自匹配，供显式 error_type
    # 直接渲染标签/类别；文本推断时也只在出现这些稳定名字时命中）——
    ("service_timeout", re.compile(r"service_timeout|deadline exceeded", re.I)),
    ("planning_nonconvergence", re.compile(
        r"planning_nonconvergence|non.?convergence|max_steps|未收敛|不收敛", re.I)),
    ("repeated_tool_waste", re.compile(
        r"repeated_tool_waste|tool_waste|重复浪费", re.I)),
    ("tool_execution_error", re.compile(
        r"tool_execution_error|tool execution", re.I)),
    ("output_format_error", re.compile(
        r"output_format_error|空响应|empty_response", re.I)),
    ("compression_failed", re.compile(
        r"compression_failed|compression.{0,8}fail|摘要失败", re.I)),
    ("telemetry_write_failed", re.compile(
        r"telemetry_write_failed|遥测写入失败", re.I)),
    ("user_denied", re.compile(r"user_denied", re.I)),
    ("permission_denied", re.compile(r"permission_denied", re.I)),
)

# 归因名 → 中文标签（看板与报告展示用；键必须覆盖 ERROR_KINDS 全部取值）
KIND_LABEL = {
    "quota_limited": "配额/限流",
    "auth_failed": "认证失败",
    "model_unavailable": "模型不可用",
    "context_overflow": "上下文超限",
    "timeout": "超时",
    "transport_error": "传输错误",
    "empty_response": "空响应",
    "bad_response": "请求/响应格式错误",
    "truncated_output": "输出被截断",
    "tool_denied": "工具被拒",
    "path_error": "路径不存在",
    "missing_dependency": "依赖缺失",
    "gpu_oom": "显存不足",
    "security_block": "安全拦截",
    "service_timeout": "服务超时",
    "planning_nonconvergence": "规划不收敛",
    "repeated_tool_waste": "重复浪费调用",
    "tool_execution_error": "工具执行错误",
    "output_format_error": "输出格式错误",
    "compression_failed": "上下文压缩失败",
    "telemetry_write_failed": "遥测写入失败",
    "user_denied": "用户拒绝",
    "permission_denied": "权限拒绝",
}

# HTTP 状态码兜底（错误文本没命中任何规则时用）
_STATUS_KIND = {
    400: "bad_response", 401: "auth_failed", 403: "auth_failed",
    404: "model_unavailable", 408: "timeout", 422: "bad_response",
    429: "quota_limited", 500: "model_unavailable", 502: "model_unavailable",
    503: "model_unavailable", 504: "timeout",
}

# 细类归因 → 七类问题域（issues.CATALOG_KEYS 同口径）。
# 细类回答「什么坏了」，七类回答「该找谁修」；两者都写在这里，看板与问题层才不会
# 各持一套映射。timeout 归 session 而非 model：超时的处置手段（检查点、超时档矩阵）
# 在编排/会话侧，不在模型侧。
KIND_CATEGORY = {
    "quota_limited": "model",
    "auth_failed": "model",
    "model_unavailable": "model",
    "context_overflow": "model",
    "empty_response": "model",
    "bad_response": "model",
    "truncated_output": "model",
    "gpu_oom": "resource",
    "timeout": "session",
    "transport_error": "resource",
    "tool_denied": "security",
    "security_block": "security",
    "path_error": "environment",
    "missing_dependency": "environment",
    "service_timeout": "session",
    "compression_failed": "session",
    "planning_nonconvergence": "orchestration",
    "repeated_tool_waste": "tool",
    "tool_execution_error": "tool",
    "output_format_error": "model",
    "telemetry_write_failed": "environment",
    "user_denied": "security",
    "permission_denied": "security",
}
UNKNOWN_CATEGORY = "session"


def category_of(kind: str) -> str:
    """细类归因 → 七类问题域；判不出归到 session（会话侧最保守，不误伤模型指标）。"""
    return KIND_CATEGORY.get(kind or "", UNKNOWN_CATEGORY)


def classify_error(text: object = None, status_code: object = None) -> str:
    """把错误文本 / HTTP 状态码归一成 ERROR_KINDS 里的名字；判不出返回空串。"""
    blob = "" if text is None else str(text)
    for kind, pattern in ERROR_KINDS:
        if pattern.search(blob):
            return kind
    try:
        code = int(status_code) if status_code not in (None, "") else 0
    except (TypeError, ValueError):
        code = 0
    if code:
        return _STATUS_KIND.get(code, "model_unavailable" if 500 <= code < 600 else "")
    return ""


# 终态：可以进成功率/失败率分母的状态（六个）
TERMINAL_STATUSES = ("success", "failed", "interrupted", "timeout", "quota_limited",
                     "denied")
TERMINAL_SQL = ("('success','failed','interrupted','timeout','quota_limited','denied')")

# ── FC-31 裁定 B（2026-11-05 人类原话「同意 分母裁定」）─────────────────────
# 裁定没有点名授权改 TERMINAL_STATUSES，而 A 案（把这批移出分母）要的正是那个授权，
# 所以尺子不动：无执行证据的 interrupted 继续算失败，failure_rate 口径不变。
# 换来的是硬约束——每条终态失败行必须带**可核对依据**：status_reason 要说出源里的哪个
# 信号支撑这次判定。依据缺失不许静默躺在库里：写入边界与 refresh 统一打上下面这个标记，
# kpi 单独计数，失败率因此永远带着「其中多少条说不清依据」一起读。
# 标记不是证据：它是「这里没有证据」的显式形态，补证据只能靠重采（FC-29 的 --replace）
# 或换存储（FC-30），不许由 agent 代填一句看起来合理的原因。
MISSING_ATTRIBUTION = "无依据待补（FC-31 裁定 B：仍计入失败，需重采才能补源信号）"

# 判据（别名 t = tasks）：终态、非成功、且 status_reason 与 error_type 双双为空。
# 只写这一份 SQL 形态，states / kpi / cli 都从这里取，避免四处各拼一遍口径漂移。
UNATTRIBUTED_WHERE = (
    "t.status IN " + TERMINAL_SQL + " AND t.status <> 'success' "
    "AND COALESCE(TRIM(NULLIF(t.status_reason, '')), '') = '' "
    "AND COALESCE(t.error_type, '') = ''")


def label_missing_attribution(row: dict) -> dict:
    """终态失败行既无 status_reason 又无 error_type 时，就地打 MISSING_ATTRIBUTION。

    写入边界调用（store.upsert_task）：判定本身来自适配器与状态机，缺依据说明采集面
    还没读到那个信号——把空值原样落库会让「说不清」和「说清了」在同一个分母里不可区分
    （FC-31 的 inputs：现网 36 条 status_reason 为 NULL 的终态行）。
    """
    status = str(row.get("status") or "")
    if status in TERMINAL_STATUSES and status != "success":
        if not (str(row.get("status_reason") or "").strip()
                or str(row.get("error_type") or "").strip()):
            row["status_reason"] = MISSING_ATTRIBUTION
    return row

# 九态（需求口径）：排队中 / 运行中 / 等待人工确认 / 成功 / 失败 / 中断 / 超时 /
# 配额受限 / 被拒绝。denied 与 awaiting_human 分列：后者是「还在等人」的活跃态，
# 前者是「人已明确拒绝」的终态，只有拒绝进失败率分母。
TASK_STATUSES = ("queued", "running", "awaiting_human", "success", "failed",
                 "interrupted", "timeout", "quota_limited", "denied")

STATUS_LABEL = {
    "queued": "排队中",
    "running": "运行中",
    "awaiting_human": "等待人工确认",
    "success": "成功",
    "failed": "失败",
    "interrupted": "中断",
    "timeout": "超时",
    "quota_limited": "配额受限",
    "denied": "被拒绝",
    "unknown": "无终态信号",
}
