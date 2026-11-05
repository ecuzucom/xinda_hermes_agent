"""经验沉淀层：从落库事实提炼可复用经验（规则兜底，不依赖模型）。

两条对外能力：
- `strategy_stats(conn, filters)`：按 (task_type, model, prompt_profile) 聚合的**终态效果
  快照**，是「策略效果比较」的唯一数据源（成功率/失败数/均耗/调用量），分母只算终态、
  口径与 KPI/筛选一致；
- `extract(conn, filters)`：把若干「同类反复发生」的信号固化为 lessons 候选行，每条都带
  真实 task_id 证据、样本量、指标快照（metrics_json）与稳定来源指纹（source_digest）。

生命周期纪律（幂等 + 人工闸门）：
- 经验以 candidate 落库，人工改 approved/rejected 后才可被调度引用；
- `extract` 可反复重跑：同一规则（`kind|pattern`）算出的 `lesson_id` 稳定，重跑只更新指标
  与证据、**绝不新增行**；已被人工 approved/rejected 的行，其状态与审批时间被原样保留，
  不会被下一轮采集冲回 candidate（「否决不复活」是人治闭环的底线）。
"""
from __future__ import annotations

import json

from . import errors, states
from .filters import task_scope
from .store import fetch_all, fetch_one, upsert_lesson
from .util import digest, now_iso

_MIN_SAMPLES = 3               # 终态样本不足 3 的分组不下结论（防 2 样本的假经验）
_FAIL_RATE = 0.5               # task_type 失败率达到这个比例才叫「高失败」
_TOOL_MIN_ERRORS = 3           # 工具错误候选：至少 3 次错误
_TOOL_ERR_RATE = 0.25          # 且错误率 ≥25%
_PROFILE_GAP = 0.2             # 两个 prompt_profile 成功率差至少 0.2 才值得推荐
_SLOW_TASK_MS = 10 * 60 * 1000  # >10min 的成功任务视为高耗时


def _ids(csv: str | None) -> list[str]:
    """GROUP_CONCAT 结果 → 去重且保序的真实 task_id 列表。"""
    seen: dict[str, None] = {}
    for x in (csv or "").split(","):
        x = x.strip()
        if x:
            seen.setdefault(x, None)
    return list(seen)


def _rate(num: float, den: float) -> float:
    return round(num / den, 4) if den else 0.0


def strategy_stats(conn, filters: dict | None = None,
                   min_samples: int = _MIN_SAMPLES) -> list[dict]:
    """按 (task_type, model, prompt_profile) 的终态效果快照，供策略比较与经验提炼共用。

    分母只算六终态（`errors.TERMINAL_SQL`，含 denied）；不足 `min_samples` 个终态样本的
    分组直接丢掉——样本太少的「成功率」是噪声不是洞见。scope 走 Task 7 的 `task_scope`，
    与 KPI/看板/异常同一套筛选口径。
    """
    scope, params = task_scope(filters, alias="t")
    rows = fetch_all(
        conn,
        f"""SELECT t.task_type, t.model, t.prompt_profile,
                   COUNT(*) AS terminal,
                   SUM(CASE WHEN t.status='success' THEN 1 ELSE 0 END) AS success,
                   AVG(t.duration_ms) AS avg_ms,
                   SUM(t.tool_count) AS tool_calls, SUM(t.model_count) AS model_calls
            FROM tasks t
            WHERE t.status IN {errors.TERMINAL_SQL}{scope}
            GROUP BY t.task_type, t.model, t.prompt_profile
            HAVING terminal >= ?
            ORDER BY terminal DESC""", (*params, min_samples))
    out = []
    for r in rows:
        terminal = r["terminal"] or 0
        success = r["success"] or 0
        out.append({
            "task_type": r["task_type"] or "", "model": r["model"] or "",
            "prompt_profile": r["prompt_profile"] or "",
            "terminal": terminal, "success": success, "failure": terminal - success,
            "success_rate": _rate(success, terminal),
            "avg_duration_ms": int(r["avg_ms"] or 0),
            "tool_calls": r["tool_calls"] or 0, "model_calls": r["model_calls"] or 0,
        })
    return out


def _lesson(kind: str, pattern: str, fields: dict, evidence: list[str],
            confidence: float, source: str, sample_size: int, metrics: dict) -> dict:
    lid = digest(f"{kind}|{pattern}")[:16]
    row = {
        "lesson_id": f"les-{lid}", "kind": kind, "pattern": pattern,
        "recommended_cli": "", "recommended_model": "", "tools": "",
        "prompt_strategy": "", "isolation": "", "timeout": "", "gate": "",
        "evidence": ";".join(evidence[:15]),
        "evidence_tasks": ";".join(evidence[:15]),
        "confidence": round(confidence, 2), "status": "candidate",
        "created_at": now_iso(), "approved_at": "", "rejected_at": "",
        "source": source, "source_digest": lid, "sample_size": sample_size,
        "metrics_json": json.dumps(metrics, ensure_ascii=False),
    }
    row.update({k: v for k, v in fields.items() if v})
    return row


def _store(conn, row: dict) -> None:
    """写一条经验：重跑不增行（按 lesson_id 幂等覆盖指标），且保留人工审批闸门。"""
    ex = fetch_one(conn, "SELECT status, created_at, approved_at, rejected_at "
                         "FROM lessons WHERE lesson_id=?", (row["lesson_id"],))
    if ex and ex["status"] in ("approved", "rejected"):
        # 已人工裁决的行：状态与审批时间原样保留，绝不被采集冲回 candidate
        row["status"] = ex["status"]
        row["approved_at"] = ex["approved_at"] or ""
        row["rejected_at"] = ex["rejected_at"] or ""
        row["created_at"] = ex["created_at"] or now_iso()
    row["updated_at"] = now_iso()
    upsert_lesson(conn, row)


_MODEL_CONF_CAP = 0.6   # 模型自报置信度不能替代样本量：反思候选一律封顶到此值


def upsert_model_candidate(conn, *, category: str, title: str, body: str,
                           confidence: float, evidence_ids: list[str],
                           session_id: str = "") -> dict:
    """把一条模型反思候选以幂等指纹落成 lessons 行（source=model_reflection）。

    与规则经验同库同生命周期：以 `model_{category}|{title}` 生成稳定 lesson_id，重跑只更新
    指标与证据、不新增行，也不把人工 approved/rejected 冲回 candidate。模型置信度按
    `_MODEL_CONF_CAP` 封顶——样本量与规则校验才是可信度来源，不是模型自评分。仍需人工
    approve 才会进入 promoted.md。
    """
    row = _lesson(
        kind=f"model_{category}",
        pattern=title,
        fields={"title": title, "body": body, "scope": session_id or "",
                "prompt_strategy": body},
        evidence=list(evidence_ids),
        confidence=min(float(confidence), _MODEL_CONF_CAP),
        source="model_reflection",
        sample_size=len(evidence_ids),
        metrics={"category": category, "model_confidence": confidence,
                 "evidence": list(evidence_ids), "session_id": session_id})
    _store(conn, row)
    return row


def add_legacy_candidate(conn, record: dict) -> str | None:
    """把旧版 `lessons/candidates/*.json` 的一条只读迁移进 SQLite（按内容指纹去重）。

    旧文件不回写、不删除：迁移是幂等的读入，同一 `category|title` 重跑只更新指标、
    不新增行。返回 lesson_id；记录缺 title/body 视为无效返回 None。
    """
    title = (record.get("title") or "").strip()
    body = (record.get("body") or "").strip()
    if not title or not body:
        return None
    category = (record.get("category") or "other").strip()
    evidence = [str((ev or {}).get("file", "")).strip()
                for ev in (record.get("evidence") or []) if isinstance(ev, dict)]
    evidence = [e for e in evidence if e]
    try:
        conf = float(record.get("confidence", 0.5))
    except (TypeError, ValueError):
        conf = 0.5
    sid = str(record.get("session_id") or "")
    row = _lesson(
        kind=f"model_{category}", pattern=title,
        fields={"title": title, "body": body, "scope": sid, "prompt_strategy": body},
        evidence=evidence, confidence=min(conf, _MODEL_CONF_CAP),
        source="legacy_json", sample_size=max(1, len(evidence)),
        metrics={"category": category, "migrated_from": "lessons/candidates"})
    _store(conn, row)
    return row["lesson_id"]


def extract(conn, filters: dict | None = None) -> int:
    """一轮规则经验提炼（可反复调用，幂等）。返回本轮 upsert 的经验条数。"""
    scope, params = task_scope(filters, alias="t")
    n = 0

    # 1) task_type 高失败 → 拆小/换策略
    rows = fetch_all(
        conn,
        f"""SELECT t.task_type k, MAX(t.cli) cli, COUNT(*) terminal,
                   SUM(CASE WHEN t.status='success' THEN 1 ELSE 0 END) success,
                   GROUP_CONCAT(CASE WHEN t.status<>'success' THEN t.task_id END) tids
            FROM tasks t
            WHERE t.status IN {errors.TERMINAL_SQL}
              AND t.task_type IS NOT NULL AND t.task_type <> ''{scope}
            GROUP BY t.task_type HAVING terminal >= ?""", (*params, _MIN_SAMPLES))
    for r in rows:
        terminal, success = r["terminal"], r["success"] or 0
        failure = terminal - success
        if failure < terminal * _FAIL_RATE:
            continue
        ev = _ids(r["tids"])
        metrics = {"task_type": r["k"], "terminal": terminal, "success": success,
                   "failure": failure, "failure_rate": _rate(failure, terminal)}
        _store(conn, _lesson(
            "avoid_task_type",
            f"{r['k']} 类任务终态失败 {failure}/{terminal}",
            {"recommended_cli": r["cli"],
             "prompt_strategy": f"{r['k']} 类高失败：先拆小步、重述验收条件再执行，"
                                f"连续两次同类失败即升级人工",
             "isolation": "失败聚集的工作类型一律 worktree 隔离"},
            ev, confidence=min(0.9, 0.5 + failure * 0.1),
            source="task_type_failure", sample_size=terminal, metrics=metrics))
        n += 1

    # 2) 工具错误率 → 该工具的输入模板/前置条件要修
    rows = fetch_all(
        conn,
        f"""SELECT tc.tool_name k, COUNT(*) calls, SUM(tc.is_error) errs,
                   MAX(t.cli) cli,
                   GROUP_CONCAT(CASE WHEN tc.is_error=1 THEN tc.task_id END) tids
            FROM tool_calls tc JOIN tasks t ON t.task_id = tc.task_id
            WHERE 1=1{scope}
            GROUP BY tc.tool_name HAVING errs >= ? AND errs >= calls * ?""",
        (*params, _TOOL_MIN_ERRORS, _TOOL_ERR_RATE))
    for r in rows:
        calls, errs = r["calls"], r["errs"] or 0
        ev = _ids(r["tids"])
        metrics = {"tool": r["k"], "calls": calls, "errors": errs,
                   "error_rate": _rate(errs, calls)}
        _store(conn, _lesson(
            "tool_error_rate",
            f"{r['k']} 调用错误率 {errs}/{calls}",
            {"recommended_cli": r["cli"], "tools": r["k"],
             "prompt_strategy": f"复核 {r['k']} 的入参模板与前置条件；"
                                f"连续同类失败应停止重试并升级人工"},
            ev, confidence=min(0.9, 0.4 + errs * 0.1),
            source="tool_error_rate", sample_size=calls, metrics=metrics))
        n += 1

    # 3) prompt_profile 成功率差 → 推荐更有效的那套提示策略
    profs = fetch_all(
        conn,
        f"""SELECT t.prompt_profile k, MAX(t.cli) cli, COUNT(*) terminal,
                   SUM(CASE WHEN t.status='success' THEN 1 ELSE 0 END) success,
                   GROUP_CONCAT(CASE WHEN t.status='success' THEN t.task_id END) tids
            FROM tasks t
            WHERE t.status IN {errors.TERMINAL_SQL}
              AND t.prompt_profile IS NOT NULL AND t.prompt_profile <> ''{scope}
            GROUP BY t.prompt_profile HAVING terminal >= ?""", (*params, _MIN_SAMPLES))
    scored = [(p, (p["success"] or 0) / p["terminal"]) for p in profs if p["terminal"]]
    if len(scored) >= 2:
        scored.sort(key=lambda x: x[1])
        worst, best = scored[0], scored[-1]
        if best[1] - worst[1] >= _PROFILE_GAP and best[0]["k"] != worst[0]["k"]:
            ev = _ids(best[0]["tids"])
            metrics = {"best_profile": best[0]["k"], "best_rate": round(best[1], 4),
                       "worst_profile": worst[0]["k"], "worst_rate": round(worst[1], 4),
                       "gap": round(best[1] - worst[1], 4)}
            _store(conn, _lesson(
                "profile_effective",
                f"profile「{best[0]['k']}」成功率 {best[1]:.0%} 显著高于"
                f"「{worst[0]['k']}」{worst[1]:.0%}",
                {"recommended_cli": best[0]["cli"],
                 "prompt_strategy": f"优先沿用 {best[0]['k']} 提示策略（{best[0]['k']}）；"
                                    f"{worst[0]['k']} 组合失败偏多，慎用"},
                ev, confidence=min(0.85, 0.5 + (best[1] - worst[1]) * 0.5),
                source="profile_effectiveness", sample_size=best[0]["terminal"],
                metrics=metrics))
            n += 1

    # 4) 规划不收敛 / max_steps 撞顶 → 收步长或换档
    rows = fetch_all(
        conn,
        f"""SELECT MAX(t.cli) cli, COUNT(*) n, GROUP_CONCAT(t.task_id) tids
            FROM tasks t
            WHERE (t.error_type = 'planning_nonconvergence'
                   OR t.loop_count >= 15 OR t.continuation_count > 2){scope}""", params)
    for r in rows:
        if not r["n"]:
            continue
        ev = _ids(r["tids"])
        metrics = {"nonconverging": r["n"]}
        _store(conn, _lesson(
            "max_steps",
            f"{r['cli']} 有 {r['n']} 个任务规划不收敛（撞步长上限/反复续跑）",
            {"recommended_cli": r["cli"],
             "prompt_strategy": "不收敛时缩小步长、重述验收条件或换更强模型档；"
                                "到 loop 上限应主动中断送人工，不要空转烧 token"},
            ev, confidence=0.7, source="nonconvergence", sample_size=r["n"],
            metrics=metrics))
        n += 1

    # 5) 重复浪费（同入参重放 ≥ 阈值）→ 先查缓存/台账再调用
    rows = fetch_all(
        conn,
        f"""SELECT tc.tool_name k, MAX(t.cli) cli, MAX(tc.repeat_count) mx,
                   COUNT(*) calls, GROUP_CONCAT(DISTINCT tc.task_id) tids
            FROM tool_calls tc JOIN tasks t ON t.task_id = tc.task_id
            WHERE tc.repeat_count >= ?{scope}
            GROUP BY tc.task_id, tc.tool_name, tc.repeat_key""",
        (states.REPEAT_WASTE_AT, *params))
    for r in rows:
        ev = _ids(r["tids"])
        metrics = {"tool": r["k"], "repeat_times": r["mx"], "calls": r["calls"]}
        _store(conn, _lesson(
            "repeated_waste",
            f"{r['cli']}/{r['k']} 同入参重复调用 {r['mx']} 次",
            {"recommended_cli": r["cli"], "tools": r["k"],
             "prompt_strategy": "先查缓存/台账再调用；同入参重复 2 次以上应终止该路径"},
            ev, confidence=min(0.85, 0.5 + r["mx"] * 0.05),
            source="repeated_waste", sample_size=r["calls"], metrics=metrics))
        n += 1

    # 6) 高耗时成功任务 → 拆步 / 设中间检查点
    rows = fetch_all(
        conn,
        f"""SELECT t.cli, t.task_type, COUNT(*) n, AVG(t.duration_ms) avg_ms,
                   GROUP_CONCAT(t.task_id) tids
            FROM tasks t
            WHERE t.status='success' AND t.duration_ms > ?{scope}
            GROUP BY t.cli, t.task_type""", (_SLOW_TASK_MS, *params))
    for r in rows:
        ev = _ids(r["tids"])
        mins = int((r["avg_ms"] or 0) / 60000)
        metrics = {"cli": r["cli"], "task_type": r["task_type"], "n": r["n"],
                   "avg_duration_ms": int(r["avg_ms"] or 0)}
        _store(conn, _lesson(
            "slow_task",
            f"{r['cli']}/{r['task_type']} 成功但均耗 {mins} 分钟",
            {"recommended_cli": r["cli"],
             "timeout": "为该档设中间检查点；超过 15 分钟应拆步",
             "isolation": "长任务一律 worktree 隔离，避免占用主工作区"},
            ev, confidence=0.6, source="slow_task", sample_size=r["n"], metrics=metrics))
        n += 1

    conn.commit()
    return n
