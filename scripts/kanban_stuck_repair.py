#!/usr/bin/env python3
"""看板「任务卡卡死」一键修复：跨战线扫描、归因、放链。

边界
    * 读取一律走只读 sqlite（mode=ro）逐板扫描；修复动作一律经 `hermes kanban`
      公开子命令（unblock/reclaim），落事件、走锁语义——绝不直接写 kanban.db；
    * 只自动修两类：
        (1) 基础设施崩溃型 gave_up 的头卡——worker 非零退出/网关断连（OOM、
            SIGKILL 那类），且它 blocked 正饿着 todo/ready 的孩子。unblock 会
            重置 consecutive_failures（kanban_db.unblock_task 的既定语义），
            等于把被事故吃掉的 retry 预算还回去；
        (2) 过期未放的 running claim（claim_expires 已过或 worker_pid 已死）
            → reclaim，等派发器下一 tick 重新认领；
    * 不自动碰的：block_kind ∈ {needs_input, capability}（要人/要权限的签字锚点，
      见 VALID_BLOCK_KINDS）；协议违规（rc=0 却没报 kanban_complete/block/review）
      判「需人核实」，重跑可能双写，--retry-protocol-violations 才放宽；
      blocked 无任何留痕事件的（人工直接改库/手工调整）判 manual_or_silent——
      归因不了就不代裁，只报 NEEDS_HUMAN；ready/todo 的 assignee 不在网关挂载
      profile 里（改 owner 打错字、派给已摘除角色）判 orphan_assignee 同样只报；
    * 网关自身停摆（pid 不存活/心跳过期）只诊断并给出重启命令，不代裁重启服务；
    * 常驻形态：~/.hermes/scripts/kanban_stuck_repair_cron.sh 作 --no-agent cron
      每 15 分钟跑一次，干净时零输出（静默），有修复/异常才投递飞书——
      人工手动调整或异常中断造成的饿链由此自愈并有 IM 留痕；
    * flock 单实例、--dry-run 只算不写、审计 JSONL；不常驻、不重试。
退出码: 0 = 无卡死或修复成功（含 dry-run）；1 = 有修复动作失败或网关停摆；
        2 = 配置/环境错误（hermes 找不到、看板目录缺失）。
"""
from __future__ import annotations

import argparse
import fcntl
import glob
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone

TITLE_MAX_CHARS = 46
LIST_TIMEOUT = 30

# worker 崩溃的现场指纹：网关被杀后，worker 报不出结果（owner refused /
# 断连），派发器按 crashed 计次打满 → gave_up。这类 blocked 是事故，不是任务失败。
_INFRA_CRASH = re.compile(
    r"gateway connection failed|no local fallback|kanban execution unknown"
    r"|exited with code|out of memory|oom-killed|killed",
    re.I,
)
# rc=0 却没走完成协议：活儿可能已经落了一半，机器不代裁重跑。
_PROTOCOL_VIOLATION = re.compile(r"without kanban_complete|protocol.?violation", re.I)
_HUMAN_BLOCK_KINDS = {"needs_input", "capability"}


def _now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _audit(path, **row):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": _now_iso(), **row}, ensure_ascii=False) + "\n")


def _hermes_bin():
    env = os.environ.get("INSP_HERMES_BIN", "")
    if env and os.access(env, os.X_OK):
        return env
    found = shutil.which("hermes")
    if found:
        return found
    home = os.path.expanduser("~")
    nvm = []
    for path in glob.glob(os.path.join(home, ".nvm/versions/node/*/bin/hermes")):
        try:
            nvm.append((os.path.getmtime(path), path))
        except OSError:
            continue
    nvm.sort(reverse=True)
    candidates = [p for _, p in nvm]
    candidates += [os.path.join(home, ".local/bin/hermes"), "/usr/local/bin/hermes"]
    for path in candidates:
        if os.access(path, os.X_OK):
            return path
    return None


def board_dbs(hermes_home):
    """[(slug, db_path)]，一板一项； boards/<slug>/kanban.db 是现行布局。"""
    out = []
    for db in sorted(glob.glob(os.path.join(hermes_home, "kanban", "boards", "*", "kanban.db"))):
        out.append((os.path.basename(os.path.dirname(db)), db))
    legacy = os.path.join(hermes_home, "kanban.db")
    if os.path.exists(legacy):
        out.append(("default", legacy))
    return out


def _open_ro(db_path):
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _pending_child_exists(conn, task_id):
    row = conn.execute(
        "select 1 from task_links l join tasks c on c.id = l.child_id"
        " where l.parent_id = ? and c.status in ('todo', 'ready') limit 1",
        (task_id,),
    ).fetchone()
    return row is not None


def classify_blocked(conn, task):
    """返回 (verdict, detail)：infra_crash | protocol_violation | manual_or_silent | human_or_unknown。"""
    if (task["block_kind"] or "") in _HUMAN_BLOCK_KINDS:
        return "human_or_unknown", f"block_kind={task['block_kind']}"
    ev = conn.execute(
        "select kind, payload from task_events"
        " where task_id = ? and kind in ('gave_up', 'protocol_violation')"
        " order by created_at desc, id desc limit 1",
        (task["id"],),
    ).fetchone()
    if ev is None:
        # 区分「人用 CLI block（有 blocked 事件）」与「无事件可查的静默改库」：
        # 后者是人工手动调整任务卡的最危险形态——绕过了事件留痕，归因不了就不代裁。
        any_block = conn.execute(
            "select 1 from task_events where task_id = ?"
            " and kind in ('blocked', 'auto_blocked', 'unblocked') limit 1",
            (task["id"],),
        ).fetchone()
        if any_block:
            return "human_or_unknown", "blocked 有显式封锁事件，留人处理"
        return "manual_or_silent", "blocked 无任何留痕事件（疑似直接改库/手工调整）"
    try:
        payload = json.loads(ev["payload"] or "{}")
    except ValueError:
        payload = {}
    error = str(payload.get("error") or "")
    if ev["kind"] == "protocol_violation" or _PROTOCOL_VIOLATION.search(error):
        return "protocol_violation", (
            f"rc={payload.get('exit_code')} 未按协议收口"
            f"（f={task['consecutive_failures']}/mr={payload.get('effective_limit', '?')}"
            f"，block_recurrences={task['block_recurrences']}）"
        )
    if payload.get("trigger_outcome") == "crashed" or _INFRA_CRASH.search(error):
        return "infra_crash", (
            f"gave_up/crashed（f={task['consecutive_failures']}"
            f"/mr={payload.get('effective_limit', '?')}，"
            f"block_recurrences={task['block_recurrences']}）"
        )
    return "human_or_unknown", f"末次事件 kind={ev['kind']}"


def scan_board(conn, retry_protocol_violations, served_profiles=None, now=None):
    """产出本板的 finding 列表：[{board,id,title,verdict,action,detail}]。"""
    findings = []
    now = int(now if now is not None else time.time())
    for task in conn.execute(
        "select id, title, status, assignee, block_kind, consecutive_failures,"
        " block_recurrences from tasks where status = 'blocked' order by created_at"
    ).fetchall():
        if not _pending_child_exists(conn, task["id"]):
            continue  # 没饿着孩子，不算调度事故面
        verdict, detail = classify_blocked(conn, task)
        if verdict == "infra_crash":
            action = "unblock"
        elif verdict in ("protocol_violation", "manual_or_silent"):
            action = "unblock" if (verdict == "protocol_violation"
                                   and retry_protocol_violations) else "needs_verification"
        else:
            action = "report_only"
        findings.append({"id": task["id"], "title": task["title"][:TITLE_MAX_CHARS],
                         "verdict": verdict, "action": action, "detail": detail})
    # 人工手动调整的另一个盲区：把卡派给一个不存在/未挂载的 profile（或改 owner
    # 时打错字），派发器永远认领不了，队列静默饿死。宽限 300s 避开刚建的卡。
    if served_profiles is not None:
        for task in conn.execute(
            "select id, title, assignee, created_at from tasks"
            " where status in ('ready', 'todo') and assignee is not null"
            " and assignee <> '' order by created_at"
        ).fetchall():
            if (task["assignee"] not in served_profiles
                    and task["created_at"] and task["created_at"] < now - 300):
                findings.append({
                    "id": task["id"], "title": task["title"][:TITLE_MAX_CHARS],
                    "verdict": "orphan_assignee", "action": "needs_verification",
                    "detail": f"assignee={task['assignee']} 不在网关挂载 profile 中",
                })
    for task in conn.execute(
        "select id, title, claim_expires, worker_pid from tasks"
        " where status = 'running' and claim_lock is not null"
    ).fetchall():
        stale_reason = None
        if task["claim_expires"] and task["claim_expires"] < now:
            stale_reason = f"claim 过期于 {task['claim_expires']}"
        elif task["worker_pid"] and not os.path.exists(f"/proc/{task['worker_pid']}"):
            stale_reason = f"worker pid {task['worker_pid']} 已不存在"
        if stale_reason:
            findings.append({"id": task["id"], "title": task["title"][:TITLE_MAX_CHARS],
                             "verdict": "stale_claim", "action": "reclaim",
                             "detail": stale_reason})
    return findings


def gateway_health(hermes_home):
    """(ok, lines, served_profiles)——网关活着吗、通道还连着吗、挂载了哪些 profile。"""
    lines = []
    ok = True
    served = None
    pid = None
    try:
        raw = open(os.path.join(hermes_home, "gateway.pid")).read().strip()
        try:
            pid = int(json.loads(raw).get("pid"))
        except (ValueError, AttributeError):
            pid = int(raw.split()[0])
    except (OSError, ValueError, IndexError):
        pass
    if pid is None or not os.path.exists(f"/proc/{pid}"):
        ok = False
        lines.append(f"ERROR: 网关进程不在（pid={pid}）；修复动作需要它："
                     f"hermes gateway restart（本脚本不代裁）")
        return ok, lines, served
    hb = os.path.join(hermes_home, "state", "gateway.heartbeat")
    try:
        age = time.time() - os.path.getmtime(hb)
        if age > 180:
            ok = False
            lines.append(f"WARNING: 网关心跳已 {int(age)}s 未更新（pid={pid}）")
    except OSError:
        pass
    try:
        state = json.load(open(os.path.join(hermes_home, "gateway_state.json")))
        for name, p in (state.get("platforms") or {}).items():
            if p.get("state") != "connected":
                lines.append(f"WARNING: 通道 {name} state={p.get('state')}"
                             f"（{str(p.get('error_message') or '')[:60]}）")
        if not (state.get("platforms") or {}):
            lines.append("WARNING: gateway_state 无平台记录，IM 通道未挂载")
        if state.get("served_profiles"):
            served = set(state["served_profiles"])
    except (OSError, ValueError):
        lines.append("WARNING: 读不到 gateway_state.json")
    return ok, lines, served


def apply_action(hermes_bin, board, finding, dry_run, audit_path):
    """执行单个修复动作，返回 (ok, output_tail)。"""
    verb = {"unblock": "unblock", "reclaim": "reclaim"}.get(finding["action"])
    if not verb:
        return True, ""
    if dry_run:
        _audit(audit_path, action="dry_run", board=board, task=finding["id"],
               verb=verb, verdict=finding["verdict"])
        return True, f"DRY_RUN {verb} {finding['id']}"
    cmd = [hermes_bin, "kanban", "--board", board, verb, finding["id"],
           "--reason", f"kanban_stuck_repair: {finding['verdict']}（{finding['detail']}）"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=LIST_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as exc:
        _audit(audit_path, action="error", board=board, task=finding["id"],
               verb=verb, detail=str(exc)[:200])
        return False, str(exc)
    out = (proc.stdout or proc.stderr).strip()
    _audit(audit_path, action="applied", board=board, task=finding["id"], verb=verb,
           verdict=finding["verdict"], rc=proc.returncode, out_tail=out[-200:])
    return proc.returncode == 0, out[-200:]


def main(argv=None):
    root_default = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hermes-home", default=os.environ.get(
        "HERMES_HOME") or os.path.expanduser("~/.hermes"))
    ap.add_argument("--board", default="", help="只处理这块板（slug）；缺省全板")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不修")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    ap.add_argument("--retry-protocol-violations", action="store_true",
                    help="协议违规卡也重派（默认只列「需人核实」）")
    ap.add_argument("--audit", default=os.environ.get(
        "INSP_REPAIR_AUDIT", os.path.join(root_default, "data", "logs",
                                          "kanban_stuck_repair.jsonl")))
    ap.add_argument("--lock", default=os.environ.get(
        "INSP_REPAIR_LOCK", os.path.join(root_default, "data", "logs",
                                         "kanban_stuck_repair.lock")))
    args = ap.parse_args(argv)

    if not os.path.isdir(args.hermes_home):
        print(f"ERROR: HERMES_HOME 不存在: {args.hermes_home}", file=sys.stderr)
        return 2
    boards = board_dbs(args.hermes_home)
    if args.board:
        boards = [(s, p) for s, p in boards if s == args.board]
    if not boards:
        print(f"ERROR: {args.hermes_home} 下找不到任何板", file=sys.stderr)
        return 2

    lock_fd = os.open(args.lock, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        _audit(args.audit, action="locked")
        print("SKIP: 已有另一实例在跑")
        return 0

    hermes_bin = None if args.dry_run else _hermes_bin()
    if not args.dry_run and hermes_bin is None:
        _audit(args.audit, action="error", detail="hermes not found")
        print("ERROR: 找不到 hermes 可执行文件", file=sys.stderr)
        return 2

    gw_ok, gw_lines, served_profiles = gateway_health(args.hermes_home)
    report = []
    failed = 0
    repaired = 0
    needs_human = 0
    for slug, db in boards:
        conn = _open_ro(db)
        try:
            findings = scan_board(conn, args.retry_protocol_violations,
                                  served_profiles=served_profiles)
        finally:
            conn.close()
        for f in findings:
            f["board"] = slug
            if f["action"] in ("unblock", "reclaim"):
                ok, out = apply_action(hermes_bin, slug, f, args.dry_run, args.audit)
                f["applied"] = ok
                f["output"] = out if (args.dry_run or not ok) else ""
                if ok:
                    repaired += 1 if not args.dry_run else 0
                else:
                    failed += 1
            elif f["action"] == "needs_verification":
                needs_human += 1
        report.extend(findings)
    _audit(args.audit, action="summary", boards=len(boards),
           findings=len(report), repaired=repaired, failed=failed,
           needs_verification=needs_human, gateway_ok=gw_ok, dry_run=args.dry_run)
    if args.json:
        print(json.dumps({"findings": report, "gateway_ok": gw_ok,
                          "gateway_notes": gw_lines, "repaired": repaired,
                          "failed": failed, "needs_verification": needs_human,
                          "dry_run": args.dry_run}, ensure_ascii=False, indent=1))
    else:
        for line in gw_lines:
            print(line)
        if not report:
            print("OK: 各板未发现卡死型任务链（blocked 饿链/过期 claim）")
        for f in report:
            if f["action"] in ("unblock", "reclaim"):
                mark = ("DRY_RUN_" + f["action"].upper()) if args.dry_run else (
                    "REPAIRED" if f.get("applied") else "REPAIR_FAILED")
            else:
                mark = {"needs_verification": "NEEDS_HUMAN",
                        "report_only": "REPORT"}.get(f["action"], f["action"].upper())
            print(f"[{f['board']}] {f['id']} {mark} {f['verdict']} "
                  f"| {f['title']} | {f['detail']}"
                  + (f" | {f['output']}" if f.get("output") else ""))
    if failed or not gw_ok:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
