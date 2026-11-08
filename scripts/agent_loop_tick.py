#!/usr/bin/env python3
"""一次 tick：从 backlog 选一张卡，经固定 wrapper 建一张 Hermes kanban 卡。

边界
    * 只读 backlog，只调用 host/hermes_kanban_submit.sh，不执行卡内任务；
    * 每 tick 最多建一张卡；同任务已有卡则跳过，避免重复派单；
    * 看板卡已到终态而台账还停在 planned 时回填台账（只碰 auto 卡），见
      `_reconcile_ledger`——不回填的话查重会把死卡永远当成"在飞"；
    * 全局在飞 ≤ MAX_GLOBAL_INFLIGHT（跨战线板统计），有卡在跑就不派新单；
    * flock 单实例、超时、审计 JSONL；不常驻、不重试、不自动合并/部署。

用法
    python3 host/agent_loop_tick.py --project-root <repo-root>
    python3 host/agent_loop_tick.py --dry-run
退出码: 0 = 无卡/跳过/成功/ dry-run；1 = Hermes 或 wrapper 失败；2 = 配置错误
"""
import argparse
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

# 每条战线一份 host/hermes_kanban_submit.sh，wrapper 内的 BOARD 是硬编码固定边界
# （OpenClaw 侧只放开「往这张固定看板建一张卡」这一个动作，不接受参数覆盖）。
# 所以去重读的看板一律**从要派单的那个 wrapper 里读回来**（见 `wrapper_board`）：
# 另给一个板名就会出现"A 板查不到、B 板重复建"，正是每 tick ≤1 卡要防的踩踏。
DEFAULT_BOARD = "inspect-robot-ws"
TITLE_MAX_BYTES = 200
BODY_MAX_BYTES = 16384
TICK_TIMEOUT = 120
# G-2 方案 A（2026-11-05 人类批准，见 docs/05）：ollama 只有一个推理槽
# （5.6GiB 权重 + 2.3GiB KV + 1.6GiB 计算图 = 9.5GiB，双槽 13.4GiB > 12GiB），
# 多条泳道同打不是并行而是排队（实测中位 8s → 136s）。所以约束放在派单侧：
# 全局在飞卡数 < 本值才允许建卡；改大不会变快，只会把延迟摊得更长。
MAX_GLOBAL_INFLIGHT = 1
# 项目角色各自对应同名 Hermes profile。缺 profile 时 tick 直接失败，
# 避免再产生 coder-a/tester-a 那类无人认领的卡。
PROFILE_MAP = {
    "coordinator": "coordinator",
    "architect": "architect",
    "engineer": "engineer",
    "reviewer": "reviewer",
    "documenter": "documenter",
}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _audit(path, **row):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": _now(), **row}, ensure_ascii=False) + "\n")


def _truncate_bytes(text, limit):
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    return data[:limit].decode("utf-8", "ignore").rstrip()


def _hermes_bin():
    env = os.environ.get("INSP_HERMES_BIN", "")
    if env and os.access(env, os.X_OK):
        return env
    found = shutil.which("hermes")
    if found:
        return found
    # cron 的 PATH 是 /usr/bin:/bin，而 hermes 装在 nvm 的 node bin 下 ——
    # 只认 PATH 的派单器会在 cron 里 100% 报「找不到 hermes 可执行文件」，
    # 而这条错误在日志里静默刷了几天都没人发现（2026-11-05 复算：54 次）。
    home = os.path.expanduser("~")
    nvm = []
    for path in glob.glob(os.path.join(home, ".nvm/versions/node/*/bin/hermes")):
        try:
            nvm.append((os.path.getmtime(path), path))
        except OSError:
            continue                      # 断链/权限问题直接跳过，不赌它可用
    nvm.sort(reverse=True)
    candidates = [p for _, p in nvm]
    candidates += [os.path.join(home, ".local/bin/hermes"), "/usr/local/bin/hermes"]
    for path in candidates:
        if os.access(path, os.X_OK):
            return path
    return None


def wrapper_board(wrapper_path):
    """从派单入口里读回它硬编码的看板名；读不到返回空串。"""
    try:
        with open(wrapper_path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return ""
    matched = re.search(r'^\s*BOARD=["\']([^"\']+)["\']', text, re.M)
    return matched.group(1) if matched else ""


def _card_rows(hermes_bin, board):
    """返回看板可见卡的 {"title","status"} 列表；读不到就返回 None，调用方按失败关闭处理。

    只取 title 不够：status 是台账回填的唯一依据。少了它，一张跑完或已熔断的卡
    会被查重永远当成"在飞"，队首就此堵死（2026-11-08 实测 289 次 tick 只 created
    3 张，其中 AG-15 一张挡了 24 次）。字段名按 CLI 实际输出容错，缺失即空串。
    """
    cmd = [hermes_bin, "kanban", "--board", board, "list", "--json"]
    try:
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, timeout=TICK_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return None, (proc.stderr or "").strip()[-500:]
    try:
        doc = json.loads(proc.stdout or "[]")
    except ValueError:
        return None, "kanban list 输出不是合法 JSON"
    if isinstance(doc, dict):
        doc = doc.get("tasks") or doc.get("items") or []
    if not isinstance(doc, list):
        return None, "kanban list JSON 结构未知"
    rows = []
    for item in doc:
        if isinstance(item, dict):
            rows.append({
                "title": str(item.get("title") or ""),
                "status": str(item.get("status") or item.get("state") or "").lower(),
            })
    return rows, None


# 看板终态 →台账该走到的状态。done 一族必须逐级走：plan.TRANSITIONS 只认
# planned→in_progress→review→done，跳级会被 set_status 判违规并抛 ValueError。
_BOARD_DONE = ("done", "completed", "complete", "closed")
_BOARD_DEAD = ("blocked", "cancelled", "canceled", "withdrawn")
_WALK_TO_DONE = ("in_progress", "review", "done")


def _reconcile_ledger(plan, backlog, task, board_status, dry_run=False):
    """看板卡已终态而台账还停在 planned 时，把台账推到对应状态。返回 (old,new) 或 None。

    两条收窄是有意的，不要放宽：
      * 只碰台账仍是 `planned` 的卡——那是本脚本自己在建卡时写进去的；`in_progress`
        及以后可能正被人驱动，机器不代裁。
      * 只碰 `risk_level == "auto"`——confirm/human 卡离开队列要人签字锚点
        （plan.HUMAN_SIGNED_OFF_STATES），回填不该成为绕过签字的侧门。
    其它看板状态（running/todo/archived/空串）一律不动，留给查重按原样跳过。
    dry_run=True 时只算不写：回填是改台账，和建卡一样属于 dry-run 不许碰的副作用。
    """
    if task.get("risk_level") != "auto" or task.get("status") != "planned":
        return None
    if board_status in _BOARD_DONE:
        steps = _WALK_TO_DONE
    elif board_status in _BOARD_DEAD:
        steps = ("blocked",)
    else:
        return None
    if not dry_run:
        note = f"tick reconciled: 看板卡终态 {board_status}"
        for step in steps:
            plan.set_status(backlog, task["id"], step, note=note)
    return "planned", steps[-1]


def _division_boards(module_root):
    """registry.legion.yaml 里的战线看板名（divisions 下的 - id:）。读不到返回空列表。

    战线真源只存在于枢纽仓；各战线跑的是 host/ 的 vendored 副本，module_root 下没有
    这份 registry。若不兜底到 WS_ROOT，闸就只看得见自己那块板 —— 跨战线串行形同没装。
    """
    ws_root = os.environ.get("WS_ROOT", "/tools/workspace")
    candidates = [
        os.path.join(module_root, "registry.legion.yaml"),
        os.path.join(ws_root, "hermes-agent", "registry.legion.yaml"),
    ]
    path = next((p for p in candidates if os.path.isfile(p)), "")
    if not path:
        return []
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return []
    boards, in_divisions = [], False
    for line in lines:
        if re.match(r"^divisions\s*:", line):
            in_divisions = True
            continue
        if in_divisions and re.match(r"^\S", line):
            break
        if not in_divisions:
            continue
        matched = re.match(r"^\s*-\s+id:\s*(\S+)\s*$", line)
        if matched and matched.group(1) not in boards:
            boards.append(matched.group(1))
    return boards


def _board_running(hermes_bin, board):
    """某看板 running 状态卡数；读不到返回 (None, 错误)，调用方按失败关闭处理。"""
    cmd = [hermes_bin, "kanban", "--board", board, "stats"]
    try:
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, timeout=TICK_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0:
        return None, (proc.stdout or "").strip()[-300:]
    matched = re.search(r"^\s*running\s+([0-9]+)\s*$", proc.stdout or "", re.M)
    if not matched:
        return None, "stats 输出里没有 running 行"
    return int(matched.group(1)), None


def _max_global_inflight():
    raw = os.environ.get("HERMES_MAX_GLOBAL_INFLIGHT", "")
    try:
        value = int(raw)
    except ValueError:
        return MAX_GLOBAL_INFLIGHT
    return value if value >= 0 else MAX_GLOBAL_INFLIGHT


def _global_inflight(hermes_bin, boards):
    """跨战线统计在飞卡数。返回 (总数, 明细, 错误)；任一看板读不到即失败关闭。"""
    detail, total = {}, 0
    for board in boards:
        count, err = _board_running(hermes_bin, board)
        if count is None:
            return None, detail, f"{board}: {err}"
        detail[board] = count
        total += count
    return total, detail, None


def _write_order(project_root, task, body):
    path = os.path.join(project_root, "data", "logs", "team", "orders",
                        f"{task['id']}.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.replace(tmp, path)
    return path


def _parse_card_id(stdout):
    matched = re.search(r"SUBMITTED task=(\S+)", stdout or "")
    return matched.group(1) if matched else ""


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent 循环 tick（单次派单）")
    parser.add_argument(
        "--project-root",
        default=os.environ.get("INSP_PROJECT_ROOT")
        or os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
    parser.add_argument("--module-root", help="agentops 所在仓库，默认同 --project-root")
    parser.add_argument("--backlog", help="默认 <project-root>/agentops/loop/backlog.yaml")
    parser.add_argument(
        "--board", default=os.environ.get("INSP_KANBAN_BOARD"),
        help="要去重的看板名；默认取派单入口 wrapper 内硬编码的那一行")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    root = os.path.realpath(args.project_root)
    module_root = os.path.realpath(args.module_root or root)
    backlog = os.path.realpath(
        args.backlog or os.path.join(root, "agentops", "loop", "backlog.yaml"))
    wrapper = os.environ.get(
        "INSP_KANBAN_WRAPPER", os.path.join(root, "host", "hermes_kanban_submit.sh"))

    # 去重看板以 wrapper 为准（不是以默认值为准）：非默认战线不再需要额外配置，
    # 而给了 --board 却和 wrapper 的固定板不一致时，宁可一单不发。
    bound = wrapper_board(wrapper)
    board = args.board or bound or DEFAULT_BOARD
    if bound and board != bound:
        # 去重读 A 板、派单落 B 板 = 同名卡每 tick 重复派发，正是"每 tick 最多一张卡"要防的踩踏。
        print(f"ERROR: 要去重的看板 {board} 与派单入口 {wrapper} 内固定的 {bound} 不一致；"
              f"去掉 --board 或改成 {bound}。", file=sys.stderr)
        return 2

    audit = os.environ.get(
        "INSP_TICK_AUDIT", os.path.join(root, "data", "logs", "agent_loop_tick.jsonl"))
    lock_path = os.environ.get(
        "INSP_TICK_LOCK", os.path.join(root, "data", "logs", "agent_loop_tick.lock"))

    os.makedirs(os.path.dirname(audit) or ".", exist_ok=True)
    lock_fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        _audit(audit, action="locked")
        print("LOCKED: 已有 tick 在运行")
        return 0

    sys.path.insert(0, module_root)
    try:
        from agentops.loop import plan
    except (ImportError, SyntaxError) as exc:
        _audit(audit, action="error", detail=f"import: {exc}")
        print(f"ERROR: 无法导入 agentops.loop.plan: {exc}", file=sys.stderr)
        return 2

    try:
        data = plan.load(backlog)
    except (OSError, ValueError) as exc:
        _audit(audit, action="error", detail=f"backlog: {exc}")
        print(f"ERROR: backlog 校验失败: {exc}", file=sys.stderr)
        return 2

    task = plan.select_next(data)
    if task is None:
        _audit(audit, action="no_task")
        print("NO_TASK: backlog 没有可开工的卡")
        return 0

    role = task["owner"]
    profile = PROFILE_MAP.get(role)
    if not profile:
        _audit(audit, action="error", task=task["id"], detail=f"owner: {role}")
        print(f"ERROR: 任务 {task['id']} 的 owner 不在角色映射: {role}", file=sys.stderr)
        return 2

    hermes_home = os.environ.get("HERMES_HOME", os.path.expanduser("~/.hermes"))
    profile_dir = os.path.join(hermes_home, "profiles", profile)
    if not os.path.isdir(profile_dir):
        detail = f"profile 不在盘上: {profile_dir}"
        _audit(audit, action="error", task=task["id"], role=role, detail=detail)
        print(f"ERROR: {detail}；先运行 host/install_hermes_roles.sh", file=sys.stderr)
        return 1

    title = f"[{task['id']}][{role}] " + " ".join(str(task["objective"]).split())
    title = _truncate_bytes(title, TITLE_MAX_BYTES)
    meta = (f"\n## 9. 运行元数据\n"
            f"- project_role: {role}\n"
            f"- hermes_profile: {profile}\n"
            f"- backlog: {os.path.relpath(backlog, root)}\n")
    body = _truncate_bytes(plan.work_order(task),
                           BODY_MAX_BYTES - len(meta.encode("utf-8"))) + meta

    hermes_bin = _hermes_bin()
    if not hermes_bin:
        _audit(audit, action="error", task=task["id"], detail="hermes not found")
        print("ERROR: 找不到 hermes 可执行文件", file=sys.stderr)
        return 1
    rows, err = _card_rows(hermes_bin, board)
    if rows is None:
        _audit(audit, action="error", task=task["id"], detail=f"list: {err}")
        print(f"ERROR: 读取看板失败: {err}", file=sys.stderr)
        return 1

    match = next((r for r in rows if f"[{task['id']}]" in r["title"]), None)
    if match is not None:
        # 回填放在全局在飞闸**之前**：它是记账不是派单，板再忙也该把死卡让位，
        # 否则一张熔断卡会把整条队列堵到在飞闸永远读不到新队首。
        try:
            advanced = _reconcile_ledger(plan, backlog, task, match["status"],
                                        dry_run=args.dry_run)
        except ValueError as exc:
            _audit(audit, action="error", task=task["id"], role=role,
                   profile=profile, detail=f"reconcile: {exc}")
            print(f"ERROR: 台账回填失败: {exc}", file=sys.stderr)
            return 1
        if advanced:
            old, new = advanced
            _audit(audit, action="reconcile_dry_run" if args.dry_run else "reconciled",
                   task=task["id"], role=role, profile=profile, board=board,
                   board_status=match["status"], old=old, new=new)
            if args.dry_run:
                print(f"DRY_RUN_RECONCILE task={task['id']} {old} -> {new}"
                      f"（看板卡 {match['status']}，未写台账）")
            else:
                print(f"RECONCILED task={task['id']} {old} -> {new}"
                      f"（看板卡 {match['status']}）")
            # 只让队首让位，不在同一轮接着派下一张：本轮的在飞读数已过期，
            # 且"每 tick ≤1 卡"是上面写死的边界。下一轮 tick 自然取到新队首。
            return 0
        _audit(audit, action="skip_existing", task=task["id"], role=role,
               profile=profile, board_status=match["status"])
        state = match["status"] or "状态未知"
        print(f"SKIP_EXISTING: {task['id']} 已有看板卡（{state}）")
        return 0

    # 全局在飞闸：不止本板，所有战线板共用同一张 12GB 卡上的同一个推理槽，
    # 因此别处的在飞卡同样要计入（registry.legion.yaml 是看板名的真源）。
    inflight_boards = _division_boards(module_root)
    for extra in (board, DEFAULT_BOARD):
        if extra and extra not in inflight_boards:
            inflight_boards.append(extra)
    limit = _max_global_inflight()
    running, lanes, inflight_err = _global_inflight(hermes_bin, inflight_boards)
    if running is None:
        _audit(audit, action="error", task=task["id"], detail=f"inflight: {inflight_err}")
        print(f"ERROR: 在飞卡数读不到，失败关闭不派单: {inflight_err}", file=sys.stderr)
        return 1
    if running >= limit:
        _audit(audit, action="skip_global_inflight", task=task["id"], role=role,
               profile=profile, running=running, limit=limit,
               lanes={k: v for k, v in lanes.items() if v})
        busy = " ".join(f"{k}={v}" for k, v in lanes.items() if v) or "无"
        print(f"SKIP_GLOBAL_INFLIGHT: 在飞 {running} >= 上限 {limit}，本 tick 不派单"
              f"（{busy}）")
        return 0

    if args.dry_run:
        _audit(audit, action="dry_run", task=task["id"], role=role,
               profile=profile, title=title)
        print(f"DRY_RUN task={task['id']} role={role} profile={profile}")
        print(f"TITLE {title}")
        return 0

    order = _write_order(root, task, body)
    if not os.path.isfile(wrapper) or not os.access(wrapper, os.X_OK):
        _audit(audit, action="error", task=task["id"], detail=f"wrapper: {wrapper}")
        print(f"ERROR: 派单入口不可执行: {wrapper}", file=sys.stderr)
        return 2

    cmd = [wrapper, "--title", title, "--assignee", profile, "--body", body]
    env = os.environ.copy()
    env.setdefault("HERMES_SUBMIT_CLIENT", "agent-loop-tick")
    env["INSPECT_WS"] = root
    try:
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, timeout=TICK_TIMEOUT,
            check=False, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        detail = f"{type(exc).__name__}: {exc}"
        _audit(audit, action="error", task=task["id"], detail=detail)
        print(f"ERROR: 派单失败: {detail}", file=sys.stderr)
        return 1

    card_id = _parse_card_id(proc.stdout)
    if proc.returncode != 0 or not card_id:
        detail = (proc.stderr or proc.stdout or "").strip()[-800:]
        _audit(audit, action="error", task=task["id"], role=role,
               profile=profile, rc=proc.returncode, detail=detail)
        print(f"ERROR: 派单失败 rc={proc.returncode}\n{detail}", file=sys.stderr)
        return 1

    if task["status"] == "backlog":
        try:
            plan.set_status(backlog, task["id"], "planned", note="tick dispatched")
        except ValueError as exc:
            _audit(audit, action="error", task=task["id"], card=card_id,
                   detail=f"status: {exc}")
            print(f"ERROR: 卡片已建但状态回填失败: {exc}", file=sys.stderr)
            return 1

    _audit(audit, action="created", task=task["id"], role=role, profile=profile,
           card=card_id, board=board, order=os.path.relpath(order, root))
    print(f"DISPATCHED task={task['id']} card={card_id} profile={profile} board={board}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
