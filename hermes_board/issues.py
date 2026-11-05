"""问题归因层：从落库的 tasks/tool_calls/model_calls 提炼 issues 行。

七个类别（与需求口径一致）：
  model          模型侧（429/超时/截断/认证/不可用/幻觉迹象）
  tool           工具侧（高频失败/异常耗时/重复调用）
  session        会话侧（上下文丢失/压缩事件/中断恢复）
  orchestration  任务编排（无效继续指令/重复重试）
  environment    环境配置（路径错误/依赖缺失/权限不足/环境漂移）
  security       安全拦截（门禁拒绝/审批等待）
  resource       资源瓶颈（显存/磁盘/服务未启动）

每条 issue 带：证据引用（evidence_refs）、影响范围（occurrences）、
复现口径（repro=指纹规则）、修复建议（suggestion）、优先级（priority）。
"""
from __future__ import annotations

import re
from typing import Any

from . import errors
from .store import fetch_all, upsert_issue
from .util import digest, now_iso

# (category, error_type/文本规则, 标题, 建议, 优先级)
# error_type 取值来自 errors.ERROR_KINDS（全仓唯一真源），所以每条规则都带对应归因名；
# 纯文本规则保留，用来兜住只写在 input_head 里的老数据。
# 规则之间**不是**首命中即止：analyze 对每条规则各扫一遍，命中就出一条 issue，因此
# 同一行可能同时进两类。这是有意的——一行错误常同时暴露两个层面的问题，压成一条会
# 丢掉可执行的修复线索；重复由 (cli, 类别, 标题) 指纹去重。
_ATTRIBUTION: tuple[tuple[str, re.Pattern, str, str, str], ...] = (
    ("model", re.compile(r"quota_limited|rate_limited|429|overloaded", re.I),
     "模型限流/过载", "降低并发或切换备用模型档；调度侧为重试加指数退避", "high"),
    ("model", re.compile(r"auth_failed|401|403", re.I),
     "模型认证失败", "检查 API key 是否轮换/失效；凭据走环境变量而非明文", "high"),
    ("model", re.compile(r"model_unavailable|503", re.I),
     "模型不可用", "确认模型已 pull（ollama list）；服务重启后注册健康探针", "high"),
    ("model", re.compile(r"context_overflow", re.I),
     "上下文超限", "减少单轮携带的历史与工具 schema；提前触发压缩或拆小任务", "high"),
    ("model", re.compile(r"truncated", re.I),
     "输出被截断（finish_reason=length）", "上调 max_output 或压缩提示词；长任务拆分步骤", "medium"),
    ("model", re.compile(r"empty_response", re.I),
     "模型返回空响应", "记 request_id 后重试一次；连续空响应应换模型档，不要原地死循环", "medium"),
    ("model", re.compile(r"bad_response|invalid request", re.I),
     "请求/响应格式错误", "核对消息角色交替与工具 schema；必要时升级 CLI 版本", "medium"),
    ("resource", re.compile(r"cuda|oom|out of memory|显存", re.I),
     "显存不足(OOM)", "换更小量化档(如 q4)或减小 num_ctx；避免多实例并载", "high"),
    ("resource", re.compile(r"connection refused|econnrefused|11434|not running|down", re.I),
     "推理服务未启动/不可达", "为 ollama/云端通道加启动探针与看门狗；看板侧标记通道离线", "high"),
    ("resource", re.compile(r"transport_error", re.I),
     "模型通道传输错误", "区分是本地端口不通还是公网抖动：先看同一时间窗其它 CLI 是否同错", "medium"),
    ("environment", re.compile(r"no such file|not found|enoent|path", re.I),
     "路径/文件不存在", "派单 prompt 里给绝对路径并先做存在性断言；worktree 挂载点复核", "medium"),
    ("environment", re.compile(r"permission denied|eacces|权限", re.I),
     "权限不足", "区分沙箱/主仓权限边界；写操作走 worktree+外层代提交", "medium"),
    ("environment", re.compile(r"dependency|module|import|cannot find (artifact|module)", re.I),
     "依赖缺失", "构建前跑依赖预检脚本；锁定版本清单入库", "medium"),
    ("session", re.compile(r"timeout|timed out|deadline", re.I),
     "调用/任务超时", "为长任务设中间检查点；超时档按 CLI x 模型矩阵单独调", "medium"),
    ("security", re.compile(r"security_block|sandbox|untrusted folder|"
                            r"read-only file system", re.I),
     "沙箱/安全策略拦截", "属环境策略拒绝：核对 sandbox 边界与只读挂载，不靠放宽门禁绕过", "medium"),
    ("security", re.compile(r"tool_denied|approval|awaiting|gate|blocked|denied by", re.I),
     "安全门禁拦截/待人工审批", "属预期行为：任务保持可见，人工裁决后放行；不得放宽阈值", "low"),
    # —— Task 8 补齐的失败分类（对应需求「为什么会没执行成功」的其余半域）——
    ("orchestration", re.compile(r"planning_nonconvergence|nonconverge|不收敛", re.I),
     "任务规划不收敛", "缩小单步粒度、重述验收条件，或换更强模型档；空转到 loop 上限应主动中断升级人工", "medium"),
    ("tool", re.compile(r"repeated_tool_waste|重复调用|repeat", re.I),
     "重复调用浪费", "同入参连续失败应立即停手：改输入、换工具，或直接升级人工，别把预算敲在同一动作上", "medium"),
    ("tool", re.compile(r"tool_execution_error|tool_error", re.I),
     "工具执行错误", "核对工具入参模板与前置条件；区分工具本身缺陷与调用方式不当，前者换工具后者修 prompt", "medium"),
    ("model", re.compile(r"output_format_error|format|parse|invalid json|schema", re.I),
     "输出格式错误", "收紧输出约束（JSON schema/结构化提示）并在消费侧做兜底解析；连续格式错应换更稳的模型档", "medium"),
    ("session", re.compile(r"compression_failed|compress|compact", re.I),
     "上下文压缩失败", "压缩摘要丢失关键事实会导致后续轮跑偏：核对压缩触发阈值与摘要保留策略，必要时拆小任务", "medium"),
    ("environment", re.compile(r"telemetry_write_failed|telemetry|write failed", re.I),
     "遥测写入失败", "事件落盘失败会让看板失真：检查遥测目录权限与磁盘余量，写失败须可见而非静默丢弃", "high"),
)

CATALOG_KEYS = ("model", "tool", "session", "orchestration", "environment",
               "security", "resource")


def _row_issue(category: str, kind: str, title: str, suggestion: str,
               priority: str, cli: str, evidence: list[str],
               first_seen: str, last_seen: str, impact: str, repro: str) -> dict:
    fp = digest(f"{cli}|{category}|{kind}|{title}")[:20]
    return {
        "issue_id": f"iss-{fp}", "category": category,
        "severity": "error" if priority in ("high",) else "warn",
        "fingerprint": fp, "title": f"[{cli or 'multi'}] {title}",
        "cli": cli, "occurrences": len(evidence),
        "first_seen": first_seen or now_iso(), "last_seen": last_seen or now_iso(),
        "impact": impact, "repro": repro, "suggestion": suggestion,
        "priority": priority,
        "evidence_refs": ";".join(evidence[:20]),
    }


def analyze(conn) -> int:
    """扫描全库错误信号 → upsert issues。返回问题条数。"""
    issues: list[dict] = []

    # sqlite 无 REGEXP，取全量错误行在 Python 侧按规则匹配（保持 stdlib）
    model_errs = fetch_all(
        conn, "SELECT call_id, cli, ts, error_type, model FROM model_calls "
              "WHERE error_type IS NOT NULL AND error_type != ''")
    tool_errs = fetch_all(
        conn, "SELECT call_id, cli, ts, tool_name, error_type, input_head, exit_code "
              "FROM tool_calls WHERE is_error = 1")
    task_errs = fetch_all(
        conn, "SELECT task_id, cli, started_at, ended_at, status, error_type "
              "FROM tasks WHERE status IN "
              "('failed','timeout','interrupted','quota_limited','denied')")

    by_cli: dict[str, list[dict]] = {}
    for r in model_errs + tool_errs:
        by_cli.setdefault(r["cli"] or "unknown", []).append(r)
    by_cli.setdefault("", [])

    for cli, rows in by_cli.items():
        if not cli:
            continue
        for cat, pat, title, sug, prio in _ATTRIBUTION:
            hits = [r for r in rows
                    if pat.search(str(r.get("error_type") or ""))
                    or pat.search(str(r.get("input_head") or ""))]
            if not hits:
                continue
            stamps = sorted(h["ts"] for h in hits if h.get("ts"))
            issues.append(_row_issue(
                cat, title, title, sug, prio, cli,
                [h["call_id"] for h in hits],
                stamps[0] if stamps else "", stamps[-1] if stamps else "",
                impact=f"{len(hits)} 次调用命中该规则（cli={cli}）",
                repro=f"error_type/input 匹配 /{pat.pattern}/"))

    # 2) 任务失败 TopN（按状态聚合）
    agg: dict[tuple, list[dict]] = {}
    for t in task_errs:
        agg.setdefault((t["cli"], t["status"], t["error_type"] or ""), []).append(t)
    for (cli, status, etype), rows in agg.items():
        if len(rows) < 2 and status != "failed":
            continue
        stamps = sorted(r["started_at"] for r in rows if r["started_at"])
        cat = "session" if status == "interrupted" else (
            errors.category_of(etype) if etype else "model")
        title = f"任务状态={status}" + (f"（{etype}）" if etype else "")
        issues.append(_row_issue(
            cat, "task_status", title,
            "先看同类别低层 issue 再决定：编排问题常在超时与中断的交界处",
            "medium" if len(rows) < 5 else "high", cli,
            [r["task_id"] for r in rows],
            stamps[0] if stamps else "", stamps[-1] if stamps else "",
            impact=f"{len(rows)} 个任务处于 {status}",
            repro="tasks.status + error_type 聚合"))

    # 3) 工具重复失败 / 高频失败（tool 类）
    tf: dict[tuple, list[dict]] = {}
    for r in tool_errs:
        tf.setdefault((r["cli"], r["tool_name"]), []).append(r)
    for (cli, tool), rows in tf.items():
        if len(rows) < 3:
            continue
        stamps = sorted(r["ts"] for r in rows if r.get("ts"))
        issues.append(_row_issue(
            "tool", "repeat_failure", f"工具 {tool} 反复失败",
            "复核该工具的输入模板与前置条件；连续两次同类失败应停止重试并升级人工",
            "high" if len(rows) >= 6 else "medium", cli,
            [r["call_id"] for r in rows],
            stamps[0] if stamps else "", stamps[-1] if stamps else "",
            impact=f"{len(rows)} 次失败调用",
            repro=f"tool_calls.tool_name={tool} AND is_error=1"))

    # 4) 编排问题：无效继续指令
    cont = fetch_all(
        conn, "SELECT task_id, cli, started_at FROM tasks "
              "WHERE continuation_count > 2")
    byc: dict[str, list[dict]] = {}
    for r in cont:
        byc.setdefault(r["cli"] or "unknown", []).append(r)
    for cli, rows in byc.items():
        stamps = sorted(r["started_at"] for r in rows if r["started_at"])
        issues.append(_row_issue(
            "orchestration", "spinning_continuations", "反复发送无效继续指令",
            "任务不收敛时改为：缩小步长、重述验收条件或换更强模型档",
            "medium", cli, [r["task_id"] for r in rows],
            stamps[0] if stamps else "", stamps[-1] if stamps else "",
            impact=f"{len(rows)} 个任务出现 >2 次续跑",
            repro="tasks.continuation_count > 2"))

    for iss in issues:
        upsert_issue(conn, iss)
    conn.commit()
    return len(issues)
