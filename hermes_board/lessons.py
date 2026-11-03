"""经验沉淀层：从成功/失败/高耗时任务提炼可复用经验（规则兜底，不依赖模型）。

每条 lesson 结构化字段直接对齐调度系统消费口径：
  recommended_cli / recommended_model / tools / prompt_strategy /
  isolation / timeout / gate / confidence / status(candidate)
经验先以 candidate 落库，人工或 hermes 审阅后改 approved 才可被调度引用。
"""
from __future__ import annotations

from .store import fetch_all, upsert_lesson
from .util import digest, now_iso, scrub_paths

_SLOW_TASK_MS = 10 * 60 * 1000   # >10min 视为高耗时


def _lesson(kind: str, pattern: str, fields: dict, evidence: list[str],
            confidence: float) -> dict:
    lid = digest(f"{kind}|{pattern}")[:16]
    row = {
        "lesson_id": f"les-{lid}", "kind": kind, "pattern": pattern,
        "recommended_cli": "", "recommended_model": "", "tools": "",
        "prompt_strategy": "", "isolation": "", "timeout": "", "gate": "",
        "evidence": ";".join(evidence[:15]),
        "confidence": round(confidence, 2), "status": "candidate",
        "created_at": now_iso(),
    }
    row.update({k: v for k, v in fields.items() if v})
    return row


def extract(conn) -> int:
    n = 0

    # 1) 成功且快：CLI x 模型 组合的有效模式
    good = fetch_all(
        conn, """SELECT t.cli, mc.model, COUNT(*) n, AVG(t.duration_ms) avg_ms
        FROM tasks t JOIN model_calls mc ON mc.task_id = t.task_id
        WHERE t.status='success' AND mc.error_type='' AND t.duration_ms > 0
        GROUP BY t.cli, mc.model HAVING n >= 3 ORDER BY n DESC LIMIT 20""")
    for r in good:
        lesson = _lesson(
            "effective_combo",
            f"{r['cli']} x {r['model']} 成功 {r['n']} 次（均耗 {int(r['avg_ms'] or 0)}ms）",
            {"recommended_cli": r["cli"], "recommended_model": r["model"],
             "prompt_strategy": "沿用该组合的既有提示词模板，不轻改"},
            [f"agg:{r['cli']}:{r['model']}"],
            confidence=min(0.9, 0.5 + r["n"] * 0.05))
        upsert_lesson(conn, lesson); n += 1

    # 2) 失败聚集：某 CLI x 模型 的失败率异常 → 规避建议
    bad = fetch_all(
        conn, """SELECT t.cli, COALESCE(NULLIF(mc.model,''),'unknown') model,
                 COUNT(*) n, SUM(CASE WHEN t.status IN ('failed','timeout') THEN 1 ELSE 0 END) fails
        FROM tasks t LEFT JOIN model_calls mc ON mc.task_id = t.task_id
        GROUP BY t.cli, COALESCE(NULLIF(mc.model,''),'unknown')
        HAVING n >= 4 AND 1.0*fails/n >= 0.5""")
    for r in bad:
        lesson = _lesson(
            "avoid_combo",
            f"{r['cli']} x {r['model']} 失败率 {r['fails']}/{r['n']}≥50%",
            {"recommended_cli": r["cli"],
             "prompt_strategy": "连续两次同类失败即停：缩任务粒度或升级更强模型档",
             "gate": "合入前必须过 diff 范围+脱敏双门禁"},
            [f"agg:{r['cli']}:{r['model']}"],
            confidence=min(0.9, 0.4 + r["fails"] * 0.1))
        upsert_lesson(conn, lesson); n += 1

    # 3) 高耗时成功任务 → 拆分/超时建议
    slow = fetch_all(
        conn, """SELECT task_id, cli, instruction_head, duration_ms FROM tasks
        WHERE status='success' AND duration_ms > ? LIMIT 10""", (_SLOW_TASK_MS,))
    for r in slow:
        lesson = _lesson(
            "timeout_tuning",
            f"{r['cli']} 成功但耗时 {int((r['duration_ms'] or 0)/60000)} 分钟: "
            f"{scrub_paths(r['instruction_head'] or '')[:60]}",
            {"timeout": "为该 CLI 档设置中间检查点；超过 15 分钟应拆步",
             "isolation": "长任务一律 worktree 隔离，避免占用主工作区"},
            [r["task_id"]], confidence=0.6)
        upsert_lesson(conn, lesson); n += 1

    # 4) 工具重复调用（同输入指纹 >=3 次）→ 幂等/缓存建议
    dup = fetch_all(
        conn, """SELECT tool_name, input_digest, COUNT(*) n, MAX(cli) cli
        FROM tool_calls WHERE input_digest != ''
        GROUP BY tool_name, input_digest HAVING n >= 3 LIMIT 10""")
    for r in dup:
        lesson = _lesson(
            "tool_dedup",
            f"{r['cli']}/{r['tool_name']} 同输入重复调用 {r['n']} 次",
            {"tools": r["tool_name"],
             "prompt_strategy": "先查缓存/台账再调用；重复 2 次以上应终止该路径"},
            [f"agg:{r['tool_name']}:{r['input_digest']}"], confidence=0.7)
        upsert_lesson(conn, lesson); n += 1

    # 5)  awaiting_human 多 → 审批编排经验
    human = fetch_all(
        conn, """SELECT cli, COUNT(*) n FROM tasks WHERE needs_human=1 GROUP BY cli""")
    for r in human:
        lesson = _lesson(
            "human_gate",
            f"{r['cli']} 有 {r['n']} 个任务停在等待人工确认",
            {"gate": "审批类任务保持可见不可自动通过；集中一批送审减少上下文切换"},
            [f"agg:{r['cli']}:needs_human"], confidence=0.55)
        upsert_lesson(conn, lesson); n += 1

    conn.commit()
    return n
