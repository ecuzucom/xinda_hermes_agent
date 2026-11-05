"""状态收口层：把派生出的行校准成看板可展示的八态事实。

derive 只看单个会话文件，看不到的东西在这里补：
- **排队态回填**：规划清单（origin='plan'）的卡没有 project，从同 session_id 的
  会话行回填，两张表才能按项目对齐；
- **重复调用识别**：同一任务里 tool_name + input_digest 相同的调用打 repeat_seq /
  repeat_count——「反复用同样的参数敲同一条命令」是最典型的无效功；
- **结果相关性**：标出真正决定了任务结局的那次调用（成功轮的最后一次改动 /
  失败轮里与任务同归因的调用），看板因此能一眼定位到该看哪一行；
- **僵死运行态收口**：状态还是 running、但已长时间没有新事件且进程探针未报存活的
  任务/会话，改判 interrupted——否则「运行中」会永久堆积，看板失真。

本层只读源库、只写自己的库，不触碰任何 CLI 的现场文件。
"""
from __future__ import annotations

import time
from collections import defaultdict

from . import errors
from .filters import task_scope
from .store import fetch_all, fetch_one
from .util import norm_ts, now_iso

# 超过这个分钟数没有新事件、又探不到存活进程，就认为运行态已经僵死
STALE_AFTER_MIN = 120
# plan 排队卡在其会话终态后滞留超过这个天数，收口成 interrupted
STALE_PLAN_AFTER_DAYS = 7
# 同一入参重复到第几次算「无效功」（3 次里前两次可能是合理的重试）
REPEAT_WASTE_AT = 3
# 参与结果相关性判定的工具类别：只有改动型调用能决定结局，读取型不算
_OUTCOME_KINDS = ("edit", "shell")


def backfill_projects(conn) -> int:
    """把 plan 任务卡缺的 project 从同 session_id 的会话行回填，返回补齐条数。"""
    rows = fetch_all(
        conn,
        "SELECT t.task_id, (SELECT s.project FROM sessions s "
        "  WHERE s.session_id = t.session_id AND s.project IS NOT NULL "
        "  AND s.project <> '' LIMIT 1) AS project "
        "FROM tasks t WHERE (t.project IS NULL OR t.project = '') "
        "  AND t.session_id IS NOT NULL AND t.session_id <> ''")
    stamp = now_iso()
    n = 0
    for r in rows:
        if not r["project"]:
            continue
        conn.execute("UPDATE tasks SET project=?, updated_at=? WHERE task_id=?",
                     (r["project"], stamp, r["task_id"]))
        n += 1
    return n


def mark_repeats(conn) -> dict:
    """标记重复调用：同任务内 (tool_name, input_digest) 相同即视为同一次动作的重放。

    返回 {"marked": 打标行数, "waste_groups": 达到无效功阈值的组数, "waste_calls": 这些
    组里的调用总数}。input_digest 为空的调用不参与——没有入参指纹就无从判断是否重复。
    """
    rows = fetch_all(
        conn, "SELECT call_id, task_id, tool_name, input_digest FROM tool_calls "
              "WHERE input_digest IS NOT NULL AND input_digest <> '' "
              "ORDER BY task_id, ts, call_id")
    groups: dict[tuple, list[str]] = {}
    for r in rows:
        groups.setdefault((r["task_id"], r["tool_name"], r["input_digest"]),
                          []).append(r["call_id"])

    stamp = now_iso()
    marked = 0
    waste_groups = 0
    waste_calls = 0
    for (_task, _name, _dig), call_ids in groups.items():
        total = len(call_ids)
        if total >= REPEAT_WASTE_AT:
            waste_groups += 1
            waste_calls += total
        for seq, call_id in enumerate(call_ids, 1):
            conn.execute("UPDATE tool_calls SET repeat_seq=?, repeat_count=?, "
                         "repeat_key=?, updated_at=? WHERE call_id=?",
                         (seq, total, f"{_name}:{_dig}"[:160], stamp, call_id))
            marked += 1
    return {"marked": marked, "waste_groups": waste_groups, "waste_calls": waste_calls}


def mark_related(conn) -> int:
    """标出决定任务结局的调用，返回打标行数。

    - 失败/超时/配额受限轮：与任务同 error_type 的调用即元凶；
    - 成功轮：最后一次成功的改动型调用（edit/shell）——读取型调用不决定结局；
    - 其余状态（排队/运行/等待人工/中断）没有可归因的结局，全部清零。
    """
    stamp = now_iso()
    tasks = fetch_all(conn, "SELECT task_id, status, error_type FROM tasks")
    n = 0
    for t in tasks:
        task_id, status, etype = t["task_id"], t["status"], t["error_type"] or ""
        conn.execute("UPDATE tool_calls SET related_to_outcome=0 WHERE task_id=? "
                     "AND related_to_outcome <> 0", (task_id,))
        if status in ("failed", "timeout", "quota_limited") and etype:
            cur = conn.execute(
                "UPDATE tool_calls SET related_to_outcome=1, updated_at=? "
                "WHERE task_id=? AND error_type=?", (stamp, task_id, etype))
            n += cur.rowcount or 0
        elif status == "success":
            hit = fetch_one(
                conn, "SELECT call_id FROM tool_calls WHERE task_id=? AND is_error=0 "
                      "AND tool_kind IN (%s) ORDER BY ts DESC, call_id DESC LIMIT 1"
                      % ",".join("?" for _ in _OUTCOME_KINDS),
                (task_id, *_OUTCOME_KINDS))
            if hit:
                conn.execute("UPDATE tool_calls SET related_to_outcome=1, updated_at=? "
                             "WHERE call_id=?", (stamp, hit["call_id"]))
                n += 1
    return n


def reconcile_stale(conn, stale_minutes: int = STALE_AFTER_MIN) -> dict:
    """把僵死的运行态收口成 interrupted，返回 {"tasks": n, "sessions": m}。

    运行态含 running 与 awaiting_human：等人等到进程都没了，同样不能永远挂在「等待
    人工」上——它已无从被裁决，收口成 interrupted 才会掉出在制品、进失败分母。

    判活看 `runs` 探针的三个字段联合（run.status/alive/last_heartbeat_at）：
    1. 时间：最后事件（ended_at 缺则退回 started_at）早于 cutoff——刚起/刚动的不动；
    2. 保活：只有 alive=1 且（无心跳记录或心跳仍新鲜）的 run 才挡住收口。
       - run.finished 把 alive 置 0 → 进程已退，不保活；
       - 崩溃时 alive 停在 1 但 last_heartbeat_at 陈旧 → 不保活（这正是漏写终态的僵尸）；
       - 老库 run 行没有 last_heartbeat_at（NULL）→ 视为无心跳证据，保守保活。
    探针表为空时（尚未采集）不保活，只靠时间判定。
    """
    cutoff = norm_ts(time.time() - stale_minutes * 60)
    protective: set = set()
    for r in fetch_all(conn, "SELECT run_id, last_heartbeat_at FROM runs WHERE alive=1"):
        hb = r["last_heartbeat_at"]
        if hb and hb < cutoff:
            continue
        protective.add(r["run_id"])
    stamp = now_iso()
    reason = f"超过 {stale_minutes} 分钟无新事件且进程探针未报存活"

    out = {"tasks": 0, "sessions": 0}
    for r in fetch_all(conn, "SELECT task_id, run_id, "
                             "COALESCE(NULLIF(ended_at, ''), started_at) AS last_at "
                             "FROM tasks WHERE status IN ('running','awaiting_human')"):
        if r["run_id"] in protective:
            continue
        if not r["last_at"] or r["last_at"] >= cutoff:
            continue
        conn.execute("UPDATE tasks SET status='interrupted', status_reason=?, "
                     "source_status='running', needs_human=0, updated_at=? WHERE task_id=?",
                     (reason, stamp, r["task_id"]))
        out["tasks"] += 1
    for r in fetch_all(conn, "SELECT session_key, run_id, COALESCE(NULLIF(last_event_at, ''), "
                             "ended_at) AS last_at FROM sessions WHERE status='running'"):
        if r["run_id"] in protective:
            continue
        if not r["last_at"] or r["last_at"] >= cutoff:
            continue
        conn.execute("UPDATE sessions SET status='interrupted', updated_at=? "
                     "WHERE session_key=?", (stamp, r["session_key"]))
        out["sessions"] += 1
    return out


def reconcile_stale_plan(conn, stale_days: int = STALE_PLAN_AFTER_DAYS) -> dict:
    """把「所属会话已终态、却还挂在排队里」的 plan 卡收口成 interrupted。

    规划清单不是调度队列：写卡的会话一结束，其 pending 卡就永远没有消费者，
    留在 queued 只会让看板「排队卡口」堆满死档。保守口径三条：
    1. 只有能对齐到**终态会话**（同 session_id 的 sessions 行已是终态）才收口——
       会话无行、或会话还在跑/等人工，都不动（无从确认它不会回来领卡）；
    2. 时间基准用 queued_at（plan 卡= biz.begin_at），缺失（NULL/空串）不判；
    3. 只动 origin='plan'：事件流侧的 queued 语义不同，不在本手范围。
    """
    cutoff = norm_ts(time.time() - stale_days * 86400)
    placeholders = ",".join("?" * len(errors.TERMINAL_STATUSES))
    reason = f"所属会话已终态，排队超 {stale_days} 天无进展，改判 abandoned"
    stamp = now_iso()
    n = 0
    rows = fetch_all(
        conn,
        f"""SELECT t.task_id FROM tasks t
            WHERE t.origin='plan' AND t.status='queued'
              AND NULLIF(t.queued_at, '') IS NOT NULL
              AND t.queued_at < ?
              AND EXISTS (SELECT 1 FROM sessions s
                          WHERE s.session_id = t.session_id
                            AND s.status IN ({placeholders}))""",
        (cutoff, *errors.TERMINAL_STATUSES))
    for r in rows:
        conn.execute("UPDATE tasks SET status='interrupted', status_reason=?, "
                     "needs_human=0, updated_at=? WHERE task_id=?",
                     (reason, stamp, r["task_id"]))
        n += 1
    return {"tasks": n}


def label_unattributed(conn) -> int:
    """裁定 B 的落点：给「终态失败但没有任何依据」的行打上 MISSING_ATTRIBUTION 标记。

    只填空、不覆盖：判据要求 status_reason 与 error_type 同时为空，所以上一轮适配器
    写进去的真依据不会被标记冲掉；标记本身也不冒充证据，它写的就是「这里没有证据」。
    补证据的正确路径是重采（FC-29 的 --replace）或换存储（FC-30），不是在这里代填一句
    看起来合理的原因——那会把数据盲区洗成一条有依据的失败。
    """
    before = attribution_gaps(conn)["unlabelled"]
    if not before:
        return 0
    conn.execute(
        "UPDATE tasks SET status_reason=?, updated_at=? WHERE task_id IN "
        "(SELECT t.task_id FROM tasks t WHERE " + errors.UNATTRIBUTED_WHERE + ")",
        (errors.MISSING_ATTRIBUTION, now_iso()))
    return before


def attribution_gaps(conn) -> dict:
    """按裁定 B 的口径给「失败行里说不清依据的有多少条」，两栏含义不同：

    unlabelled  连标记都没有（说明这库没跑过收口）——机判门 `check-attribution` 对此红；
    marked      已显式承认的盲区——不挡门，但必须与 failure_rate 同屏读，
                否则「失败率」会被当成一个每条都有依据的数字。
    """
    row = fetch_one(
        conn, f"""SELECT
            SUM(CASE WHEN {errors.UNATTRIBUTED_WHERE} THEN 1 ELSE 0 END) AS unlabelled,
            SUM(CASE WHEN t.status_reason = ? THEN 1 ELSE 0 END) AS marked
            FROM tasks t
            WHERE t.status IN {errors.TERMINAL_SQL} AND t.status <> 'success'""",
        (errors.MISSING_ATTRIBUTION,))
    by_cli = fetch_all(
        conn, f"""SELECT t.cli,
                 SUM(CASE WHEN t.status_reason = ? THEN 1 ELSE 0 END) AS marked,
                 SUM(CASE WHEN {errors.UNATTRIBUTED_WHERE} THEN 1 ELSE 0 END) AS unlabelled
                 FROM tasks t
                 WHERE t.status IN {errors.TERMINAL_SQL} AND t.status <> 'success'
                 GROUP BY t.cli ORDER BY marked DESC, unlabelled DESC""",
        (errors.MISSING_ATTRIBUTION,))
    return {"unlabelled": row["unlabelled"] or 0, "marked": row["marked"] or 0,
            "by_cli": by_cli}


def rollup(conn) -> dict:
    """八态汇总：总体 / 按 cli / 按项目 / 按来源（plan vs turn）。

    分母口径分开给：`terminal_rate` 只算终态（errors.TERMINAL_STATUSES），排队中/
    运行中/等待人工不计入成功率分母——把在制品算进分母会让成功率随队列长度漂移。
    """
    rows = fetch_all(conn, "SELECT cli, project, origin, status, COUNT(*) AS n "
                           "FROM tasks GROUP BY cli, project, origin, status")
    by_status: dict[str, int] = {s: 0 for s in errors.TASK_STATUSES}
    by_cli: dict[str, dict[str, int]] = {}
    by_project: dict[str, dict[str, int]] = {}
    by_origin: dict[str, dict[str, int]] = {}
    total = 0
    for r in rows:
        n, status = r["n"], r["status"] or "unknown"
        total += n
        by_status[status] = by_status.get(status, 0) + n
        for bucket, key in ((by_cli, r["cli"] or "unknown"),
                            (by_project, r["project"] or "未归属"),
                            (by_origin, r["origin"] or "turn")):
            slot = bucket.setdefault(key, {})
            slot[status] = slot.get(status, 0) + n
    terminal = sum(by_status.get(s, 0) for s in errors.TERMINAL_STATUSES)
    return {
        "total": total,
        "by_status": by_status,
        "by_cli": by_cli,
        "by_project": by_project,
        "by_origin": by_origin,
        "terminal": terminal,
        "terminal_rate": round(by_status.get("success", 0) / terminal, 4) if terminal else None,
        "awaiting_human": by_status.get("awaiting_human", 0),
        "queued": by_status.get("queued", 0),
    }


def repeat_waste(conn, filters: dict | None = None, limit: int = 20) -> list[dict]:
    """重复调用浪费点 TopN（工具调用监测的「该修什么」清单）。"""
    scope, params = task_scope(filters, alias="t")
    return fetch_all(
        conn,
        f"""SELECT tc.task_id, t.cli, tc.tool_name, tc.repeat_key,
                  MAX(tc.repeat_count) AS times, SUM(tc.is_error) AS errors,
                  MAX(tc.input_head) AS sample
           FROM tool_calls tc JOIN tasks t ON t.task_id = tc.task_id
           WHERE tc.repeat_count >= ?{scope}
           GROUP BY tc.task_id, tc.tool_name, tc.repeat_key
           ORDER BY times DESC, errors DESC LIMIT ?""",
        (REPEAT_WASTE_AT, *params, limit))


def stalled_queue(conn, filters: dict | None = None,
                  limit: int = 50) -> list[dict]:
    """长期停在排队中的卡：计划了却从没跑起来的部分（编排断点）。"""
    scope, params = task_scope(filters, alias="t")
    return fetch_all(
        conn, f"SELECT t.task_id, t.cli, t.project, t.session_id, t.title, "
              f"t.instruction_head, t.queued_at, t.status_reason, t.detail FROM tasks t "
              f"WHERE t.status='queued'{scope} ORDER BY COALESCE(t.queued_at, '') ASC "
              f"LIMIT ?", (*params, limit))


def recurring_failures(conn, filters: dict | None = None, limit: int = 20,
                       min_fails: int = 2) -> list[dict]:
    """同类复发榜：按 instruction_digest 聚合，列出反复带着同一归因失败的工作项。

    README 的核心命题是「同类 bug 反复发生、教训不沉淀」。失败 TopN 按错误类型统计，
    看不出「是不是同一件事在反复踩坑」；这里以工作项（入参指纹）为轴，一个 digest
    带归因地失败 ≥min_fails 次才算复发。只数 `error_type` 非空的失败：没有根因归因的
    终态（多为系统注入的 prompt 或无信号中断）不是「可沉淀的同类 bug」，混进来会把榜
    变成噪声堆。`resolved=1` 表示同一件事最终成功过（已自愈，排到榜尾），
    `resolved=0` 表示至今没做成——这才是真正该沉淀成 lesson 的那一类。
    """
    scope, sparams = task_scope(filters, alias="t")
    rows = fetch_all(
        conn,
        f"""SELECT t.instruction_digest,
                   MAX(t.instruction_head) AS sample,
                   MAX(t.cli) AS cli,
                   SUM(CASE WHEN t.status IN {errors.TERMINAL_SQL}
                            AND t.status <> 'success'
                            AND t.error_type <> '' THEN 1 ELSE 0 END) AS fails,
                   SUM(CASE WHEN t.status = 'success' THEN 1 ELSE 0 END) AS oks,
                   GROUP_CONCAT(DISTINCT NULLIF(t.error_type, '')) AS error_types
            FROM tasks t
            WHERE t.instruction_digest IS NOT NULL AND t.instruction_digest <> ''{scope}
            GROUP BY t.instruction_digest
            HAVING fails >= ?
            ORDER BY SUM(CASE WHEN t.status = 'success' THEN 1 ELSE 0 END) > 0,
                     fails DESC
            LIMIT ?""", (*sparams, min_fails, limit))
    for r in rows:
        r["resolved"] = 1 if (r["oks"] or 0) > 0 else 0
    return rows


def stale_active(conn, filters: dict | None = None, limit: int = 20,
                 stale_minutes: int = STALE_AFTER_MIN) -> list[dict]:
    """陈旧活动榜：还挂在 running/awaiting_human，但最后事件已早于 cutoff 的任务。

    这是「检测」视图，不改库——reconcile_stale 才是「收口」的那只手，它会带着 run
    联合判活把真正僵死的改判 interrupted。这里刻意把 run 的 alive/last_heartbeat_at
    一起带出来，好让看板区分「心跳新鲜的长任务」和「探针都哑了的僵尸」，据此决定
    是先观察还是该介入。queued 是在制品、不属于活动态，绝不入选（它走 stalled_queue）。
    """
    cutoff = norm_ts(time.time() - stale_minutes * 60)
    scope, params = task_scope(filters, alias="t")
    return fetch_all(
        conn,
        f"""SELECT t.task_id, t.cli, t.status, t.run_id, t.started_at,
                   COALESCE(NULLIF(t.ended_at, ''), t.started_at) AS last_at,
                   r.alive, r.last_heartbeat_at
            FROM tasks t LEFT JOIN runs r ON r.run_id = t.run_id
            WHERE t.status IN ('running','awaiting_human')
              AND COALESCE(NULLIF(t.ended_at, ''), t.started_at) < ?{scope}
            ORDER BY last_at ASC LIMIT ?""",
        (cutoff, *params, limit))


def model_retry(conn, filters: dict | None = None, limit: int = 20) -> list[dict]:
    """高重试榜：单个任务里模型调用 attempt 冲到 3+ 或带错调用 3+ 的（网络/配额预警）。

    一次模型请求内部重试到第 3 次，往往意味着本地模型 OOM 重启、或远程限流/传输抖动；
    反复带错则是要单独盯的成本黑洞。只按 task_id 聚合 model_calls，阈值给得保守（3）。
    """
    scope, params = task_scope(filters, alias="t")
    return fetch_all(
        conn,
        f"""SELECT mc.task_id, MAX(t.cli) AS cli,
                  MAX(mc.attempt) AS max_attempt, MAX(mc.max_attempts) AS max_attempts,
                  SUM(CASE WHEN mc.error_type IS NOT NULL AND mc.error_type <> ''
                       THEN 1 ELSE 0 END) AS errors,
                  COUNT(*) AS calls,
                  GROUP_CONCAT(DISTINCT NULLIF(mc.error_type, '')) AS error_types
           FROM model_calls mc JOIN tasks t ON t.task_id = mc.task_id
           WHERE 1=1{scope}
           GROUP BY mc.task_id
           HAVING max_attempt >= 3 OR errors >= 3
           ORDER BY max_attempt DESC, errors DESC LIMIT ?""",
        (*params, limit))


def nonconvergence(conn, filters: dict | None = None, limit: int = 20) -> list[dict]:
    """不收敛榜：规划反复续跑、循环数异常高的任务（Agent 在同一团转圈出不来）。

    显式归因 planning_nonconvergence 直接入选；没有该标签但 continuation_count>2 或
    loop_count>=15 的也纳入——这类「模型没报错、却在空转」是任务规划不收敛的早期信号，
    越早暴露越省 token。
    """
    scope, params = task_scope(filters, alias="t")
    return fetch_all(
        conn,
        f"""SELECT t.task_id, t.cli, t.status, t.error_type,
                  t.continuation_count, t.loop_count, t.instruction_head
           FROM tasks t
           WHERE (t.error_type = 'planning_nonconvergence'
                  OR t.continuation_count > 2
                  OR t.loop_count >= 15){scope}
           ORDER BY t.loop_count DESC, t.continuation_count DESC LIMIT ?""",
        (*params, limit))


def slow_outliers(conn, filters: dict | None = None, limit: int = 20) -> list[dict]:
    """慢离群榜：同 task_type 内显著超过基线的成功任务（相对慢，不是绝对慢）。

    门槛写死在函数里以防虚报：同类型至少 3 个成功样本才建立基线（2 个以下没有统计意义，
    宁可漏报不误报）；阈值取 max(10 分钟, 2×均值)——既挡住「整类都很快、稍微慢点就报警」，
    也挡住「整类都很慢、2×均值反而更宽松」的失衡。均值把离群样本自身算进去会拉高阈值，
    但门槛 3 个样本时影响有限，宁可保守。duration_ms 缺失或非成功的任务不进基线。
    """
    scope, params = task_scope(filters, alias="t")
    rows = fetch_all(
        conn,
        f"""SELECT t.task_id, t.cli, t.task_type, t.duration_ms
            FROM tasks t
            WHERE t.status = 'success' AND t.duration_ms IS NOT NULL
              AND t.task_type IS NOT NULL AND t.task_type <> ''{scope}
            ORDER BY t.duration_ms DESC""", params)
    by_type: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_type[r["task_type"]].append(r)
    out: list[dict] = []
    for ttype, group in by_type.items():
        if len(group) < 3:
            continue
        durations = [g["duration_ms"] for g in group]
        mean = sum(durations) / len(durations)
        threshold = max(600_000, 2 * mean)
        for g in group:
            if g["duration_ms"] > threshold:
                out.append({**g, "threshold_ms": int(threshold), "mean_ms": int(mean)})
    out.sort(key=lambda r: r["duration_ms"], reverse=True)
    return out[:limit]


def anomalies(conn, filters: dict | None = None, limit: int = 20) -> dict:
    """七类异常模式汇总（只读观察层，不改任何状态）。

    固定七键，每键一份带证据的榜单，全部接受 Task 7 的 filters 走同一 task_scope 口径：
    recurring_failures 复发同类 / repeat_waste 重复入参空转 / stalled_queue 排队卡口 /
    stale_active 陈旧活动 / model_retry 高重试 / nonconvergence 不收敛 / slow_outliers 慢离群。
    看板、Web、报告都消费这一个入口，异常口径因此只有一处定义。
    """
    return {
        "recurring_failures": recurring_failures(conn, filters, limit),
        "repeat_waste": repeat_waste(conn, filters, limit),
        "stalled_queue": stalled_queue(conn, filters, limit),
        "stale_active": stale_active(conn, filters, limit),
        "model_retry": model_retry(conn, filters, limit),
        "nonconvergence": nonconvergence(conn, filters, limit),
        "slow_outliers": slow_outliers(conn, filters, limit),
    }


def reconcile(conn, stale_minutes: int = STALE_AFTER_MIN) -> dict:
    """一轮状态收口（采集之后、出报告之前调用）。"""
    stats = {"projects_backfilled": backfill_projects(conn),
             "stale": reconcile_stale(conn, stale_minutes),
             "stale_plan": reconcile_stale_plan(conn)}
    # 放在两条收口之后：它们自己会写依据，先跑就不会把刚写好的依据当成空值。
    stats["unattributed_labelled"] = label_unattributed(conn)
    stats.update({"repeat_" + k: v for k, v in mark_repeats(conn).items()})
    stats["related_marked"] = mark_related(conn)
    stats["rollup"] = rollup(conn)
    conn.commit()
    return stats
