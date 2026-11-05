"""派生层：SessionDoc 统一事件流 → tasks / tool_calls / model_calls / events 行。

切轮（一个会话 = 若干任务轮），两种精度：
- **事件流源**（segments）自带 `turn_id` → 按 id 精确归组；没有 turn_id 的前导事件
  （session.config.loaded 等）并入首轮，收尾事件并入末轮。
- **转录型源**（各家会话 jsonl）没有 turn_id → 每条 `role=user` 的消息开启新一轮。
- 两者都判不出的会话（纯工具/系统日志）→ 整个会话算一轮。

八态判定（取值见 errors.TASK_STATUSES）：
- 有 permission.requested 却未见同 call_ref 的 permission.resolved → `awaiting_human`；
- 有错误信号：本轮**唯一**归因是 quota_limited → `quota_limited`；否则含 timeout →
  `timeout`；其余 → `failed`；
- 无错误且有完成信号（turn.finished / assistant 回复）→ `success`；
- 无完成信号：会话仍在进行 → `running`，否则 → `interrupted`。
- `queued` 不由本层产生——排队态只存在于规划清单（adapters/plan.py）；执行态里
  「还没开始」和「日志缺失」无法区分，硬判排队会让看板虚报在制品。

为什么「只有 quota 才判配额受限」：一轮里既有构建失败又有 429 时，判成配额受限会把
真正的实现缺陷藏起来。此时状态记 `failed`，`error_type` 仍记最后一条错误信号，两条
信息都在，看板上不会互相掩盖。

所有文本在进入行数据前都已由适配器经 util.safe_text（脱敏+抹路径+截断）处理。
"""
from __future__ import annotations

import json
import re

from . import errors
from .adapters.base import Event, SessionDoc
from .util import digest, head, now_iso, parse_ts

# 转录型源没有权限事件，只能靠回复文案判断「在等人」
_HUMAN_RE = re.compile(
    r"(awaiting (human )?(approval|confirmation)|需要人工|人工确认|please (confirm|approve)"
    r"|human review required)", re.I)

# Ollama/本地端点识别：provider 或模型名带这些字样即视为本地推理
_LOCAL_RE = re.compile(
    r"(ollama|localhost|127\.0\.0\.1|:11434|qwen.*[:\-]\d|llama|deepseek-r1|phi\d?)", re.I)

# 续跑指令：识别「任务不收敛、只能靠人反复催」的编排问题
_CONTINUATION = {"继续", "继续。", "continue", "go on", "keep going", "接着做", "接着来"}

# 值得留档的过程事件：权限（等了谁）、压缩（丢了多少上下文）、循环/轮次收尾
# （为什么不收敛）。其余（每条 shell.started、每次 model.request.started）已在
# tool_calls / model_calls 里有结构化行，重复落 events 只会把库撑大。
_EVENT_KEEP_KINDS = {"permission", "compression"}
_EVENT_KEEP_TYPES = {"turn.finished", "loop.iteration.finished", "session.phase.finished"}
# 单轮事件上限：异常膨胀的 run 不该让一次采集写爆磁盘
_EVENT_LIMIT_PER_TASK = 2000


def endpoint_kind(provider: str, model: str) -> str:
    """本地推理还是云端通道（Ollama/大模型调用分析的分组维度）。"""
    return "local" if _LOCAL_RE.search(f"{provider or ''} {model or ''}") else "cloud"


def _turns(doc: SessionDoc) -> list[tuple[str, list[Event]]]:
    """切轮，返回 [(turn_id, events)]；转录型源的 turn_id 为空串。"""
    events = doc.events
    if any(e.turn_id for e in events):
        return _turns_by_id(events)
    return _turns_by_user(events)


def _turns_by_id(events: list[Event]) -> list[tuple[str, list[Event]]]:
    """按 turn_id 归组，保持首次出现顺序。"""
    groups: dict[str, list[Event]] = {}
    order: list[str] = []
    pre: list[Event] = []
    cur = ""
    for ev in events:
        if ev.turn_id:
            cur = ev.turn_id
            if cur not in groups:
                groups[cur] = []
                order.append(cur)
            groups[cur].append(ev)
        elif cur:
            groups[cur].append(ev)
        else:
            pre.append(ev)
    if not order:
        return [("", events)] if events else []
    if pre:
        groups[order[0]] = pre + groups[order[0]]
    return [(k, groups[k]) for k in order if groups[k]]


def _turns_by_user(events: list[Event]) -> list[tuple[str, list[Event]]]:
    """按 user 消息切轮；无 user 消息则整会话一轮。"""
    idxs = [i for i, e in enumerate(events) if e.role == "user"]
    if not idxs:
        return [("", events)] if events else []
    turns: list[tuple[str, list[Event]]] = []
    for pos, start in enumerate(idxs):
        end = idxs[pos + 1] if pos + 1 < len(idxs) else len(events)
        chunk = events[start:end]
        if pos == 0:
            # 首条 user 之前的系统/前导事件并入第一轮
            chunk = events[:start] + chunk
        turns.append(("", chunk))
    return [t for t in turns if t[1]]


def _kind_of(ev: Event) -> str:
    """一条错误事件的归因（唯一真源 errors.classify_error）。"""
    if not ev.is_error:
        return ""
    return errors.classify_error(ev.error_text or ev.text, ev.status_code)


def _unresolved_permissions(turn: list[Event]) -> bool:
    """有权限请求但同一 call_ref 没有裁决 → 任务卡在人工确认上。

    只看 call_ref 配对，不看文案：审批被拒（resolved + allowed=false）不是「等待中」，
    它是终态，会走错误归因那条路。
    """
    asked: set = set()
    resolved: set = set()
    for ev in turn:
        if ev.kind != "permission":
            continue
        ref = ev.call_ref or f"seq:{ev.seq}"
        if (ev.perm or {}).get("behavior") == "requested":
            asked.add(ref)
        else:
            resolved.add(ref)
    return bool(asked - resolved)


def _finished(turn: list[Event]) -> bool:
    """本轮是否收到了明确的完成信号（调用方已确保本轮无错误）。"""
    if any(ev.type == "turn.finished" for ev in turn):
        return True
    return any(ev.role == "assistant" and (ev.text or ev.model or ev.output_tokens)
               for ev in turn)


# turn.finished 里算「干完了」的原因；其余（abort 等）是异常收尾。
_NORMAL_FINISH = {"end_turn", "success", "completed"}


def _abnormal_finish(turn: list[Event]) -> str:
    """带终止原因、但原因非正常的 turn.finished → 返回该原因，否则空串。"""
    for ev in turn:
        if ev.type == "turn.finished":
            reason = (ev.req or {}).get("reason") or ""
            if reason and reason not in _NORMAL_FINISH:
                return reason
    return ""


def _explicit_terminal(turn: list[Event]) -> tuple[str, str]:
    """本轮 turn.finished 显式声明的 (status, error_type)；无显式终态则返回 ('','')。

    oagent.events.v1 在执行侧就写好九态终态与稳定 error_type，这是唯一权威；派生
    层一旦看到合法显式终态就不再靠文本推断，避免看板与 CLI 结果口径漂移。
    """
    for ev in reversed(turn):
        if ev.type != "turn.finished":
            continue
        req = ev.req or {}
        status = str(req.get("status") or "")
        if status in errors.TASK_STATUSES:
            return status, str(req.get("error_type") or "")
    return "", ""


def _status_of(turn: list[Event], err_kinds: list[str], doc: SessionDoc) -> tuple[str, str]:
    """九态判定，返回 (状态, 判定依据)。依据必须可读，否则看板上的状态无法被质疑。"""
    # 显式终态优先：CLI 已经判定的九态绝不被文本推断覆盖（denied/timeout/failed 等）。
    ex_status, ex_err = _explicit_terminal(turn)
    if ex_status and ex_status != "queued":
        if ex_err:
            return ex_status, f"turn.finished 显式终态 {ex_status}（归因 {ex_err}）"
        return ex_status, f"turn.finished 显式终态 {ex_status}"
    if _unresolved_permissions(turn):
        return "awaiting_human", "permission.requested 未见同 call_ref 的 permission.resolved"
    last_assist = next((e for e in reversed(turn) if e.role == "assistant"), None)
    if last_assist and _HUMAN_RE.search(last_assist.text or ""):
        return "awaiting_human", "末条回复文案声明等待人工确认"
    if err_kinds:
        kinds = set(err_kinds)
        if kinds == {"quota_limited"}:
            return "quota_limited", "本轮唯一错误归因是配额/限流"
        if "timeout" in kinds:
            return "timeout", f"错误归因含 timeout（全部：{'/'.join(sorted(kinds))}）"
        return "failed", f"错误归因：{err_kinds[-1]}（全部：{'/'.join(sorted(kinds))}）"
    if _finished(turn):
        abort = _abnormal_finish(turn)
        if abort:
            # 完成事件带非正常终止原因（abort 等）且无错误归因：是异常收尾，
            # 不是「干完了」——判成成功会虚高成功率。
            return "interrupted", f"turn.finished 终止原因非正常：{abort}"
        return "success", "turn.finished 或有 assistant 回复且无错误信号"
    if doc.status == "running":
        return "running", "会话仍在进行且本轮无终态信号"
    return "interrupted", "本轮没有任何终态信号"


def _tool_row_base(doc: SessionDoc, task_id: str, ev: Event, pos: int) -> dict:
    t = ev.tool or {}
    ref = str(t.get("id") or ev.call_ref or "")[:64]
    key = f"{task_id}:{ref or digest(f'{t}|{pos}')}"
    return {
        "call_id": key[:180], "task_id": task_id, "session_key": doc.session_key,
        "cli": doc.cli, "tool_name": str(t.get("name") or "unknown"),
        "tool_kind": str(t.get("kind") or "other"), "call_ref": ref,
        "input_digest": t.get("input_digest") or "",
        "input_head": t.get("input_head") or "",
        "input_bytes": t.get("input_bytes"),
        "output_digest": "", "exit_code": None, "duration_ms": ev.duration_ms,
        "is_error": 0, "error_type": "", "ts": ev.ts,
        "finished_at": None, "status": None, "aborted": 0,
        "output_chars": None, "output_bytes": None, "err_text": None,
        "cwd": t.get("cwd"), "shell_type": t.get("shell_type"),
        "permission_source": None, "allowed": None, "human_wait_ms": None,
        "is_mcp": int(bool(t.get("is_mcp"))),
    }


def _apply_tool_result(row: dict, ev: Event) -> None:
    """把结果事件回填到已发出的调用行（同一 call_ref 才算同一次调用）。"""
    t = ev.tool or {}
    ec = t.get("exit_code")
    row["exit_code"] = ec if isinstance(ec, int) and not isinstance(ec, bool) else None
    dur = t.get("duration_ms")
    row["duration_ms"] = dur if dur is not None else ev.duration_ms
    row["finished_at"] = t.get("finished_at") or ev.ts or None
    row["status"] = str(t.get("status") or "") or None
    row["aborted"] = int(bool(t.get("aborted")))
    row["output_digest"] = t.get("output_digest") or row.get("output_digest") or ""
    for key in ("input_bytes", "output_chars", "output_bytes"):
        if t.get(key) is not None:
            row[key] = t[key]
    if t.get("cwd"):
        row["cwd"] = t["cwd"]
    if t.get("shell_type"):
        row["shell_type"] = t["shell_type"]
    if t.get("is_mcp") is not None:
        row["is_mcp"] = int(bool(t["is_mcp"]))
    err_text = ev.error_text or t.get("err_text") or ""
    row["err_text"] = head(err_text, 300) or None
    bad = (bool(ev.is_error) or row["status"] in ("error", "denied")
           or (row["exit_code"] is not None and row["exit_code"] != 0))
    row["is_error"] = 1 if bad else 0
    row["error_type"] = errors.classify_error(err_text) if bad else ""


def _model_row(doc: SessionDoc, task_id: str, ev: Event, idx: int, stamp: str) -> dict:
    provider = ev.provider or doc.provider or "unknown"
    model = ev.model or doc.model or "unknown"
    req = ev.req or {}
    err_type = errors.classify_error(ev.error_text, ev.status_code) if ev.is_error else ""
    if not err_type and (ev.finish_reason or "") in ("length", "max_tokens"):
        err_type = "truncated_output"
    return {
        "call_id": f"{task_id}:m{idx}"[:180],
        "task_id": task_id, "session_key": doc.session_key, "cli": doc.cli,
        "provider": provider, "model": model,
        "endpoint_kind": endpoint_kind(provider, model),
        "ts": ev.ts, "duration_ms": ev.duration_ms,
        "input_tokens": ev.input_tokens, "output_tokens": ev.output_tokens,
        "context_window": ev.context_window or doc.ctx_len,
        "max_output": None,
        "finish_reason": ev.finish_reason or "",
        "http_status": ev.status_code,
        # kind=细类归因，code=源里的原始错误名，attribution=七类问题域（该找谁修）
        "error_type": err_type, "error_kind": err_type or None,
        "error_code": req.get("error_code") or None,
        "error_message": head(req.get("error_message") or ev.error_text or "", 300) or None,
        "attribution": errors.category_of(err_type) if err_type else None,
        "api_calls": 1, "estimated": 0,
        "finished_at": ev.ts or None,
        "request_id": ev.request_id or None,
        "request_index": req.get("request_index"),
        "attempt": req.get("attempt"), "max_attempts": req.get("max_attempts"),
        "retryable": req.get("retryable"), "will_retry": req.get("will_retry"),
        "aborted": int(bool(req.get("aborted"))),
        "empty_body": int(bool(req.get("empty_body"))),
        "truncated": int(bool(req.get("truncated"))) or int(err_type == "truncated_output"),
        "error_chain": req.get("error_chain") or None,
        "cache_read": req.get("cache_read") or 0,
        "cache_write": req.get("cache_write") or 0,
        "endpoint": req.get("endpoint") or None,
        "remote": req.get("remote") or None,
        "request_message_count": req.get("request_message_count"),
        "tool_schema_count": req.get("tool_schema_count"),
        "stop_reason": req.get("stop_reason") or ev.finish_reason or None,
        "updated_at": stamp,
    }


def _run_rows(doc: SessionDoc, stamp: str) -> list[dict]:
    """run 生命周期归一为一行（仅事件流源有 run_data）；无则空列表。

    run_id 主键：一行代表一次进程生命周期。没拿到 run.finished（崩溃）时 ended_at 为空、
    alive 保持 1，由看板 reconcile 按心跳新鲜度收口。
    """
    rd = doc.run_data or {}
    if not rd.get("run_id"):
        return []
    return [{
        "run_id": str(rd["run_id"])[:180], "cli": doc.cli,
        "pid": rd.get("pid"), "alive": int(rd.get("alive") or 0),
        "project_id": doc.project or None, "cwd": doc.cwd or None,
        "cli_version": doc.cli_version or None,
        "started_at": rd.get("started_at") or doc.started_at or None,
        "ended_at": rd.get("ended_at") or None,
        "last_heartbeat_at": rd.get("last_heartbeat_at") or doc.last_event_at or None,
        "status": rd.get("status") or None,
        "exit_code": rd.get("exit_code"),
        "updated_at": stamp,
    }]


def _event_rows(doc: SessionDoc, task_id: str, turn: list[Event],
                stamp: str) -> list[dict]:
    """过程事件留档：失败堆栈、人工审批、上下文压缩的证据链。"""
    rows: list[dict] = []
    for pos, ev in enumerate(turn):
        if not (ev.is_error or ev.kind in _EVENT_KEEP_KINDS
                or ev.type in _EVENT_KEEP_TYPES):
            continue
        if len(rows) >= _EVENT_LIMIT_PER_TASK:
            break
        detail: dict = {}
        for key in ("req", "perm"):
            val = getattr(ev, key)
            if val:
                detail.update(val)
        if ev.tool:
            detail.update({k: v for k, v in ev.tool.items()
                           if k in ("status", "exit_code", "aborted", "output_chars",
                                    "duration_ms", "permission_source", "allowed")})
        rows.append({
            "event_key": (f"{task_id}:{ev.event_id}"[:180] if ev.event_id
                          else f"{task_id}:e{pos}"[:180]),
            "schema_version": ev.schema_version or None,
            "event_id": ev.event_id or None,
            "cli": doc.cli, "session_key": doc.session_key, "task_id": task_id,
            "ts": ev.ts, "level": ev.level or ("error" if ev.is_error else "info"),
            "type": ev.type or ev.kind, "turn_id": ev.turn_id or None,
            "loop_id": ev.loop_id or None, "request_id": ev.request_id or None,
            "call_ref": ev.call_ref or None,
            "text": head(ev.error_text or ev.text or "", 400) or None,
            "detail": json.dumps(detail, ensure_ascii=False, default=str)[:1600] or None,
            "updated_at": stamp,
        })
    return rows


def derive(doc: SessionDoc) -> dict[str, list[dict]]:
    """一个会话 → {tasks, tool_calls, model_calls, events}（可直接 upsert）。"""
    out: dict[str, list[dict]] = {"tasks": [], "tool_calls": [], "model_calls": [],
                                  "events": [], "runs": []}
    stamp = now_iso()

    for seq, (turn_id, turn) in enumerate(_turns(doc), 1):
        task_id = f"{doc.session_key}#{turn_id or seq}"[:180]
        user_ev = next((e for e in turn if e.role == "user"), None)
        assist = [e for e in turn if e.role == "assistant"]
        err_events = [e for e in turn if e.is_error]
        err_kinds = [k for k in (_kind_of(e) for e in err_events) if k]
        stamps = sorted(e.ts for e in turn if e.ts)

        tool_rows: list[dict] = []
        model_rows: list[dict] = []
        # 每轮独立：跨轮复用会让上一轮未配对的结果污染下一轮的同 id 调用
        pending: dict[str, dict] = {}
        perm_by_ref: dict[str, dict] = {}

        for pos, ev in enumerate(turn):
            if ev.kind == "permission" and ev.call_ref:
                perm = ev.perm or {}
                slot = perm_by_ref.setdefault(ev.call_ref, {})
                if perm.get("source"):
                    slot["permission_source"] = perm["source"]
                if perm.get("allowed") is not None:
                    slot["allowed"] = int(bool(perm["allowed"]))
                if perm.get("wait_ms") is not None:
                    slot["human_wait_ms"] = float(perm["wait_ms"])
            if ev.tool:
                ref = str(ev.tool.get("id") or ev.call_ref or "")
                if ev.kind == "tool_call" and ref:
                    row = _tool_row_base(doc, task_id, ev, pos)
                    pending[ref] = row
                    tool_rows.append(row)
                else:
                    row = pending.pop(ref, None) if ref else None
                    if row is None:
                        row = _tool_row_base(doc, task_id, ev, pos)
                        tool_rows.append(row)
                    _apply_tool_result(row, ev)
            # 失败的模型尝试也要成行：重试链与 429 计数是「大模型调用分析」的主体，
            # 而失败尝试常常没有 usage、甚至没有 model 名。判定权交给适配器——只有被
            # 明确标成 model_request 的事件才享受这条宽松规则；转录型源的 error 消息
            # 无从确认是不是模型侧，硬塞进 model_calls 会污染模型指标。
            if ev.role == "assistant" and (ev.input_tokens or ev.output_tokens
                                           or ev.model or ev.kind == "model_request"):
                model_rows.append(_model_row(doc, task_id, ev, len(model_rows), stamp))

        # call/result 同 id 只留一行（结果字段已回填进那条调用行）
        tool_rows = list({r["call_id"]: r for r in tool_rows}.values())
        for row in tool_rows:
            perm = perm_by_ref.get(row["call_ref"])
            if perm:
                row["permission_source"] = perm.get("permission_source")
                row["allowed"] = perm.get("allowed")
                row["human_wait_ms"] = perm.get("human_wait_ms")
            row["updated_at"] = stamp

        status, status_reason = _status_of(turn, err_kinds, doc)
        err_text = ""
        if err_events:
            last = err_events[-1]
            err_text = last.error_text or last.text or ""
        # 显式终态携带的归因/画像/计数（oagent.events.v1）：只覆盖显式提供过的字段，
        # 缺省时仍回退到从结构化行算出的值，兼容不带这些字段的老事件。
        fin_req = next(((e.req or {}) for e in reversed(turn)
                        if e.type == "turn.finished"), {})
        started_req = next(((e.req or {}) for e in turn if e.type == "turn.started"), {})
        ex_err_type = str(fin_req.get("error_type") or "")
        task_type = (str(fin_req.get("task_type") or started_req.get("task_type") or "")
                     or None)
        prompt_profile = (str(fin_req.get("prompt_profile")
                              or started_req.get("prompt_profile") or "") or None)

        def _pick(exp, fallback):
            return exp if exp is not None else fallback

        instruction = (user_ev.text if user_ev else doc.title) or ""
        loop_count = sum(1 for e in turn if e.type == "loop.iteration.started")
        num_turns = 0
        for ev in turn:
            if ev.type == "turn.finished":
                num_turns = (ev.req or {}).get("num_turns") or num_turns
        if not num_turns:
            num_turns = len(model_rows) or len(tool_rows)
        compactions = [(e.req or {}).get("tokens_before") or 0
                       for e in turn if e.kind == "compression"]
        exit_codes = [r["exit_code"] for r in tool_rows if r["exit_code"] is not None]
        exit_code = next((c for c in exit_codes if c != 0),
                         exit_codes[-1] if exit_codes else None)

        dur = None
        if len(stamps) >= 2:
            a, b = parse_ts(stamps[0]), parse_ts(stamps[-1])
            if b >= a > 0:
                dur = int((b - a) * 1000)

        detail = {
            "turn_reasons": [(e.req or {}).get("reason") for e in turn
                             if e.type in ("turn.finished", "loop.iteration.finished")
                             and (e.req or {}).get("reason")],
            "loop_ids": sorted({e.loop_id for e in turn if e.loop_id}),
            "permission_asks": [head(p.get("ask"), 160) for p in perm_by_ref.values()
                                if p.get("ask")],
            "completeness": doc.counts.get("data_completeness", ""),
        }

        out["tasks"].append({
            "task_id": task_id, "session_key": doc.session_key,
            "session_id": doc.session_id or None, "cli": doc.cli, "seq": seq,
            "run_id": doc.run_id or None, "turn_id": turn_id or None,
            "origin": "turn", "project": doc.project or None,
            "task_type": task_type, "prompt_profile": prompt_profile,
            "instruction_digest": digest(instruction),
            "instruction_head": head(instruction, 160),
            "title": head(instruction or doc.title, 240) or None,
            "started_at": stamps[0] if stamps else "",
            "ended_at": stamps[-1] if stamps else "",
            "queued_at": None,
            "duration_ms": dur,
            "status": status, "status_reason": status_reason,
            "source_status": doc.status or None,
            "error_type": _pick(ex_err_type or None, err_kinds[-1] if err_kinds else ""),
            "error_fingerprint": (digest(f"{doc.cli}:{(err_kinds[-1] if err_kinds else ex_err_type)}:{head(err_text, 80)}")
                                  if (err_kinds or ex_err_type) else ""),
            "error_detail": head(err_text, 600) or None,
            "detail": json.dumps(detail, ensure_ascii=False, default=str)[:1600],
            "needs_human": 1 if status == "awaiting_human" else 0,
            "human_wait_ms": (sum(r["human_wait_ms"] or 0.0 for r in tool_rows
                                  if r.get("permission_source") == "user") or None),
            "model": doc.model or None, "provider": doc.provider or None,
            "permission_mode": doc.permission_mode or None,
            "is_subagent": int(bool(doc.is_subagent)),
            "input_tokens": _pick(fin_req.get("in_tok"),
                                  sum(e.input_tokens or 0 for e in assist)),
            "output_tokens": _pick(fin_req.get("out_tok"),
                                   sum(e.output_tokens or 0 for e in assist)),
            "cache_read_tokens": sum((e.req or {}).get("cache_read") or 0 for e in assist),
            "cache_write_tokens": sum((e.req or {}).get("cache_write") or 0 for e in assist),
            "tokens_before_compact": max(compactions) if compactions else 0,
            "tool_count": _pick(fin_req.get("tool_calls"), len(tool_rows)),
            "tool_error_count": _pick(fin_req.get("tool_err"),
                                      sum(1 for r in tool_rows if r["is_error"])),
            "model_count": _pick(fin_req.get("model_req"), len(model_rows)),
            "model_error_count": _pick(fin_req.get("model_fail"),
                                       sum(1 for m in model_rows if m["error_type"])),
            "error_count": len(err_events),
            "exit_code": exit_code,
            "loop_count": loop_count, "num_turns": num_turns,
            "continuation_count": sum(
                1 for e in turn if e.role == "user"
                and (e.text or "").strip().lower() in _CONTINUATION),
            "outcome_summary": head(doc.output_summary
                                    or fin_req.get("answer")
                                    or (assist[-1].text if assist else ""), 200) or None,
            "archived": 1 if doc.archived else 0,
            "updated_at": stamp,
        })
        out["tool_calls"].extend(tool_rows)
        out["model_calls"].extend(model_rows)
        out["events"].extend(_event_rows(doc, task_id, turn, stamp))

    out["runs"] = _run_rows(doc, stamp)
    return out
