"""任务卡下发（submit）、控制（control）、调整（adjust）与执行情况查看（status）。

需求真源：docs/14-task-dispatch-and-execution-view.md（下发/查看）与
docs/18-worktree-priority-and-card-sets.md §0/§2（工作树形态与优先级三段同尺）。
安全边界与下游 wrapper（各项目 host/hermes_kanban_submit.sh）同形且更严：
  * 外部动作只有 `hermes kanban --board <slug> <verb>`，verb 取自固定白名单
    （FR-D1：create + 八个生命周期动词 + edit），不代理 chat/exec/daemon/dispatch；
  * assignee/标题/正文/预算/工作树/分支/任务 id 全部白名单校验，
    越界 REFUSED、退出码 2（FR-D2/D3）；
  * 永不拼 shell：subprocess 列表参数，正文走临时文件（FR-D4）；
  * 每次调用（含被拒的）追一行 JSONL 审计，只存正文长度与哈希（FR-D6）；
  * 卡面急迫度带到看板时给出映射与实档，带不过去不许静默丢（FR-P3）。
查看侧不在此层重算口径：status 直接复用 hermes_board.kanban 的只读观察卡。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from hermes_board import kanban

# FR-D2 的白名单常量。角色枚举的规范真源是 docs/04-legion-roles.md，
# 这五个值同时是 host wrapper 与 tick 校验用的那份，改一处必须三处对账。
ASSIGNEES = ("coordinator", "architect", "engineer", "reviewer", "documenter")
TITLE_MAX_BYTES = 200
BODY_MAX_BYTES = 16384
# 缺省时限 1800s 不是拍脑袋：四板 17 次 completed run 的实测分布是
# p25=136s / 中位=648s / p75=2650s / p90=5369s（2026-11-07 复算，见 docs/14 §3），
# 旧缺省 900s 只覆盖 59% 的历史成功 run——缺省本身就制造超时型 blocked。
RUNTIME_MIN, RUNTIME_MAX, RUNTIME_DEFAULT = 60, 7200, 1800
RETRY_MIN, RETRY_MAX, RETRY_DEFAULT = 1, 5, 2
CREATED_BY_MAX_BYTES = 64
# 卡面急迫度的域按方言两把尺（真源 docs/02-card-schema.md §1.1）：v2 中枢 0..9，
# v1 campaign 0..100。派单接受到 0..100 是为了两边都能原样递进来，不在此重定义域。
CARD_PRIORITY_MIN, CARD_PRIORITY_MAX = 0, 100
REASON_MAX_BYTES = 200
PARENT_MAX = 8
TASK_ID_MAX_BYTES = 64
TASK_IDS_MAX = 20
PATH_MAX_BYTES = 512
EXIT_REFUSED = 2
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# 工作树形态与上游 `hermes kanban create --workspace` 的文档串同形（当场复算 HC-02）：
# scratch | worktree | worktree:<path> | dir:<path>
WORKSPACE_BARE = ("scratch", "worktree")
WORKSPACE_PREFIXES = ("worktree:", "dir:")
# `hermes kanban block --kind` 的四档（同样取自 --help 当场复算）。只透传字面值，
# 本层不重新归类：dependency 会等父卡自动回 todo，needs_input/capability 才需要人。
BLOCK_KINDS = ("capability", "dependency", "needs_input", "transient")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@-]{0,99}$")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,63}$")
PROFILE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# FR-P3 的映射：看板侧 priority 实测只有 0/1/2 三档（docs/18 §0 那条复算），
# 所以卡面 0..100 归一到 0..9 后压到三档。映射写死在这里并在回显里说出来，
# 是为了「高档掉成低档」这件事可被复算，而不是静默发生在下游默认值里。
BOARD_PRIORITY_TIERS = ((8, 2), (4, 1), (0, 0))


class Refused(Exception):
    """被参数/白名单拒绝（FR-D2/D3），退出码 2，不产生卡片。"""


class _Parser(argparse.ArgumentParser):
    """argparse 层面的参数拒绝并入本包口径：一行 `REFUSED:` + 一行审计。

    默认实现只往 stderr 倒 usage 全文再 exit 2 —— 既不写 REFUSED，也不落台账，
    于是「被拒的调用」在审计面上消失，与 FR-D6 每条调用都留痕相违；
    裸 `--created-by -x`（值形似选项）走的正是这条路，白名单根本轮不到。
    """

    def error(self, message: str):
        print(f"REFUSED: {message}", file=sys.stderr)
        _audit({"ts": round(time.time(), 3), "stage": "parse",
                "verb": None, "client": None, "board": None, "assignee": None,
                "tasks": None, "title": None,
                "max_runtime": None, "max_retries": None, "body_bytes": None,
                "workspace": None, "declared_priority": None, "board_priority": None,
                "source": "none", "body_sha": "", "task_id": None,
                "dry_run": False, "rc": EXIT_REFUSED,
                # 只存 argparse 的报错原文（不含正文；上限防台账被撑爆）
                "argparse_error": str(message)[:200]})
        sys.exit(EXIT_REFUSED)


def _audit_path() -> Path:
    env = os.environ.get("HERMES_DISPATCH_AUDIT") or ""
    if env:
        return Path(env)
    return kanban.hermes_home() / "logs" / "hermes_dispatch_audit.jsonl"


def _audit(entry: dict) -> None:
    """审计尽力而为：台账写不进不能掩盖主流程结果（与 host wrapper 同口径）。"""
    path = _audit_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def find_hermes_bin() -> str:
    """定位 hermes 可执行：HERMES_DISPATCH_BIN → PATH → nvm 安装位。"""
    env = os.environ.get("HERMES_DISPATCH_BIN") or ""
    if env:
        found = shutil.which(env)
        if found:
            return found
        raise SystemExit(f"ERROR: HERMES_DISPATCH_BIN 指向的可执行不存在：'{env}'")
    found = shutil.which("hermes")
    if found:
        return found
    cands = sorted(Path.home().glob(".nvm/versions/node/*/bin/hermes"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    if cands:
        return str(cands[0])
    raise SystemExit("ERROR: 找不到 hermes 可执行文件（设 HERMES_DISPATCH_BIN 或检查安装）")


def _validate_title(title: str) -> str:
    title = title.strip()
    if not title:
        raise Refused("--title 不能为空")
    if title.startswith("-") or _CONTROL.search(title):
        raise Refused("--title 须为单行且不能以 '-' 开头")
    if len(title.encode("utf-8")) > TITLE_MAX_BYTES:
        raise Refused(f"--title 超过 {TITLE_MAX_BYTES} 字节")
    return title


def _validate_created_by(value: str) -> str:
    """派单方标识同属自由串：它会写进卡片 created_by 与审计行，按 --title 同一档受控。

    不校验的话，一个以 '-' 开头的值会被下游 hermes 当成选项、含换行的值会污染
    单行台账；裸 `--created-by -x` 另有 argparse 先挡（它只报 usage、不落审计）。
    """
    client = (value or "").strip()
    if not client or client.startswith("-") or _CONTROL.search(client):
        raise Refused("--created-by 须为非空单行且不能以 '-' 开头")
    if len(client.encode("utf-8")) > CREATED_BY_MAX_BYTES:
        raise Refused(f"--created-by 超过 {CREATED_BY_MAX_BYTES} 字节")
    return client


def _read_body(body: str | None, body_file: str | None) -> tuple[bytes, str, str]:
    """返回 (正文字节, 来源标记, sha 前 12 位)；无正文时三者为空。"""
    if body is not None and body_file:
        raise Refused("--body 与 --body-file 互斥")
    if body_file:
        src = Path(body_file)
        if src.is_symlink() or not src.is_file():
            raise Refused(f"正文文件不是普通文件或不存在：'{body_file}'")
        data = src.read_bytes()
        source = "body-file"
    elif body is not None:
        data = body.encode("utf-8")
        source = "inline"
    else:
        return b"", "none", ""
    if len(data) > BODY_MAX_BYTES:
        raise Refused(f"正文超过 {BODY_MAX_BYTES} 字节（{len(data)}）")
    return data, source, hashlib.sha256(data).hexdigest()[:12]


def _resolve_board(slug: str) -> dict:
    boards = {b["slug"]: b for b in kanban.discover_boards()}
    if slug not in boards:
        avail = ", ".join(sorted(boards)) or "（HERMES_HOME 下没有可读看板库）"
        raise Refused(f"看板不存在：'{slug}'（可用: {avail}）")
    return boards[slug]


def _validate_workspace(value: str) -> str:
    """工作树入参：`scratch | worktree | worktree:<path> | dir:<path>`（FR-D8）。

    带路径的两种形态里，路径只受「不以 - 开头、无控制字符、长度上限」三条约束：
    它是原样交给 `hermes kanban create --workspace` 的一个 argv，不经 shell，
    但形似选项的串会被下游 argparse 当成 flag，所以这条必须挡在本仓。
    """
    ws = (value or "").strip()
    if not ws or ws.startswith("-") or _CONTROL.search(ws):
        raise Refused("--workspace 须为单行、不以 '-' 开头的非空串")
    if ws in WORKSPACE_BARE:
        return ws
    for prefix in WORKSPACE_PREFIXES:
        if ws.startswith(prefix):
            path = ws[len(prefix):]
            if not path or _CONTROL.search(path):
                raise Refused(f"--workspace 的 {prefix[:-1]} 路径部分为空或含控制字符")
            if len(path.encode("utf-8")) > PATH_MAX_BYTES:
                raise Refused(f"--workspace 路径超过 {PATH_MAX_BYTES} 字节")
            return f"{prefix}{path}"
    raise Refused("--workspace 只接受 scratch / worktree / worktree:<path> / dir:<path>")


def _validate_branch(value: str) -> str:
    branch = (value or "").strip()
    if not branch or branch.startswith("-") or _CONTROL.search(branch):
        raise Refused("--branch 须为单行且不能以 '-' 开头")
    if not BRANCH_RE.fullmatch(branch):
        raise Refused("--branch 只接受 git ref 常见字符（字母数字与 . _ / @ -），"
                      f"收到 {len(branch)} 字节串")
    return branch


def _validate_task_ids(values: list[str], name: str = "--task") -> list[str]:
    ids: list[str] = []
    for raw in values:
        tid = (raw or "").strip()
        if not tid or tid.startswith("-") or _CONTROL.search(tid):
            raise Refused(f"{name} 须为单行且不能以 '-' 开头：'{raw}'")
        if not TASK_ID_RE.fullmatch(tid):
            raise Refused(f"{name} 形态不合法：'{tid}'")
        if len(tid.encode("utf-8")) > TASK_ID_MAX_BYTES:
            raise Refused(f"{name} 超过 {TASK_ID_MAX_BYTES} 字节：'{tid}'")
        if tid not in ids:
            ids.append(tid)
    if not ids:
        raise Refused(f"至少要给出一个 {name}")
    if len(ids) > TASK_IDS_MAX:
        raise Refused(f"{name} 一次最多 {TASK_IDS_MAX} 张（收到 {len(ids)}）")
    return ids


def _validate_free_text(value: str, limit: int, name: str) -> str:
    """reason/result/summary 这类会进单行 argv 或单字段的自由串，按 --title 同一档受控。"""
    text = (value or "").strip()
    if not text or text.startswith("-") or _CONTROL.search(text):
        raise Refused(f"{name} 须为非空单行且不能以 '-' 开头")
    if len(text.encode("utf-8")) > limit:
        raise Refused(f"{name} 超过 {limit} 字节")
    return text


def card_priority_tier(declared: int) -> int:
    """卡面急迫度 → 看板 tiebreaker 档（FR-P3 的映射，唯一实现位）。

    先把两方言归一到 0..9（v1 的 0..100 去掉末位量级：50→5、97→9），再按
    `BOARD_PRIORITY_TIERS` 压成三档——看板现网只用 0/1/2（docs/18 §0 复算），
    把 90 原样递过去只会得到一个和邻居们不同尺的孤立数。
    """
    norm = declared if declared <= 9 else declared // 10
    for floor, tier in BOARD_PRIORITY_TIERS:
        if norm >= floor:
            return tier
    return BOARD_PRIORITY_TIERS[-1][1]


def _run_hermes(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _emit_failure(proc, action: str) -> int:
    print(f"ERROR: {action} 退出码 {proc.returncode}", file=sys.stderr)
    if proc.stderr:
        print(proc.stderr.strip(), file=sys.stderr)
    return proc.returncode


def _parse_task_id(stdout: str) -> str:
    try:
        return str(json.loads(stdout).get("id") or "")
    except (ValueError, AttributeError):
        return ""


def cmd_submit(args) -> int:
    entry = {"ts": round(time.time(), 3), "stage": "submit", "verb": "create",
             "client": (args.created_by or "")[:CREATED_BY_MAX_BYTES],
             "board": args.board, "assignee": args.assignee,
             "tasks": None,
             "title": args.title or "", "max_runtime": args.max_runtime,
             "max_retries": args.max_retries, "body_bytes": 0, "source": "none",
             "body_sha": "", "workspace": args.workspace,
             "declared_priority": args.priority, "board_priority": None,
             "task_id": None, "dry_run": bool(args.dry_run),
             "rc": None}
    try:
        client = _validate_created_by(args.created_by)
        entry["client"] = client
        board = _resolve_board(args.board)
        if args.assignee not in ASSIGNEES:
            raise Refused(f"assignee 不在白名单: '{args.assignee}'（可选: {' '.join(ASSIGNEES)}）")
        title = _validate_title(args.title or "")
        entry["title"] = title
        if not (RUNTIME_MIN <= args.max_runtime <= RUNTIME_MAX):
            raise Refused(f"--max-runtime 须在 {RUNTIME_MIN}..{RUNTIME_MAX}")
        if not (RETRY_MIN <= args.max_retries <= RETRY_MAX):
            raise Refused(f"--max-retries 须在 {RETRY_MIN}..{RETRY_MAX}")
        body_bytes, entry["source"], entry["body_sha"] = _read_body(args.body, args.body_file)
        entry["body_bytes"] = len(body_bytes)

        # 缺省工作树位不动（docs/18 §6：改缺省属行为变更，与 FC-11 并发配额互相影响，
        # 先出读数与代价，不在本卡里改）：显式传了才按四种形态校验。
        workspace = args.workspace
        if workspace is None:
            if args.branch or args.project:
                raise Refused("--branch/--project 只对工作树形态有意义，须显式给 --workspace")
            if board.get("workdir"):
                workspace = f"dir:{board['workdir']}"
        else:
            workspace = _validate_workspace(workspace)
            if args.branch and not workspace.startswith("worktree"):
                raise Refused("--branch 只与 worktree / worktree:<path> 搭配")
        entry["workspace"] = workspace

        if args.priority is not None and not (
                CARD_PRIORITY_MIN <= args.priority <= CARD_PRIORITY_MAX):
            raise Refused(f"--priority 须在 {CARD_PRIORITY_MIN}..{CARD_PRIORITY_MAX}")
        tier = card_priority_tier(args.priority) if args.priority is not None else None
        entry["board_priority"] = tier
        raw_parents = list(args.parent or [])
        if len(raw_parents) > PARENT_MAX:
            raise Refused(f"--parent 最多 {PARENT_MAX} 个（收到 {len(raw_parents)}）")
        parents = _validate_task_ids(raw_parents, "--parent") if raw_parents else []

        cmd = [find_hermes_bin(), "kanban", "--board", args.board, "create",
               "--assignee", args.assignee,
               "--max-runtime", str(args.max_runtime),
               "--max-retries", str(args.max_retries),
               "--created-by", client, "--json"]
        if workspace:
            cmd += ["--workspace", workspace]
        if args.branch:
            cmd += ["--branch", _validate_branch(args.branch)]
        if args.project:
            cmd += ["--project", _validate_free_text(args.project, 64, "--project")]
        if args.priority is not None:
            cmd += ["--priority", str(tier)]
        for pid in parents:
            cmd += ["--parent", pid]
        tmp = None
        try:
            if body_bytes:
                fd, tmp = tempfile.mkstemp(prefix="hermes_dispatch_body.")
                with os.fdopen(fd, "wb") as fh:
                    fh.write(body_bytes)
                cmd += ["--body-file", tmp]
            cmd += ["--", title]
            if args.dry_run:
                print("DRY_RUN", shlex.join(cmd))
                _echo_priority(args.priority, tier)
                entry["rc"] = 0
                _audit(entry)
                return 0
            proc = _run_hermes(cmd, args.timeout)
        finally:
            if tmp:
                os.unlink(tmp)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        entry["rc"] = EXIT_REFUSED
        _audit(entry)
        return EXIT_REFUSED

    if proc.returncode != 0:
        rc = _emit_failure(proc, "hermes kanban create")
        entry["rc"] = rc
        _audit(entry)
        return rc
    task_id = _parse_task_id(proc.stdout)
    if not task_id:
        print("ERROR: 已创建但无法解析任务 id，原始输出如下:", file=sys.stderr)
        print(proc.stdout, file=sys.stderr)
        entry["rc"] = 1
        _audit(entry)
        return 1
    entry["task_id"], entry["rc"] = task_id, 0
    _audit(entry)
    print(f"SUBMITTED task={task_id} assignee={args.assignee} board={args.board}")
    if workspace:
        print(f"WORKSPACE {_short_workspace(workspace)}")
    _echo_priority(args.priority, tier)
    print(f"TRACK: python3 -m hermes_dispatch status --board {args.board} --card {task_id}")
    return 0


def _short_workspace(workspace: str) -> str:
    """回显不带整条本机绝对前缀：只留形态与末段（FR-W5 同一口径）。"""
    for prefix in WORKSPACE_PREFIXES:
        if workspace.startswith(prefix):
            tail = workspace.rstrip("/").split("/")[-1]
            return f"{prefix[:-1]}:…/{tail}"
    return workspace


def _echo_priority(declared, tier) -> None:
    """FR-P3：卡面急迫度带过去没有、带成了几档，必须说出来，不许静默丢。"""
    if declared is None:
        print("PRIORITY 未指定 —— 卡面不带急迫度，看板按其自身缺省排队")
        return
    if tier is None:
        print(f"PRIORITY 未透传 —— 卡面写了 {declared}，看板上没有对应读数")
        return
    print(f"PRIORITY 卡面={declared} → 看板 tiebreaker={tier}"
          f"（映射 {list(BOARD_PRIORITY_TIERS)}，看板实测只用 0/1/2）")


def _declared_priority_record(task_id: str) -> dict | None:
    """FR-P4 的「声明」那一侧：从本包台账里取这张卡当初写着的急迫度。

    只读自己的审计，不去并卡库与看板两套口径（FC-23 那条边界照旧）。
    查不到就返回 None，观察面如实说「没有派单记录」，不补一个 0 假装一致。
    """
    path = _audit_path()
    if not path.is_file():
        return None
    latest: dict | None = None
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("task_id") == task_id and \
                        rec.get("declared_priority") is not None:
                    latest = rec
    except OSError:
        return None
    return latest


def _print_card(board_slug: str, card: dict, declared: dict | None = None) -> None:
    print(f"[{board_slug}] {card['id']}  {card['title']}")
    print(f"  assignee={card['assignee']}  status={card['status']}"
          f"  created_by={card['created_by']}")
    # FR-W1/W5：工作树读数与本机绝对前缀无关，默认只出末段
    ws = card.get("workspace_kind") or "读不到"
    if card.get("workspace_path"):
        ws += f" 路径={card['workspace_path']}" + ("…（裁掉前缀）"
                                                 if card.get("workspace_path_trimmed") else "")
    if card.get("branch_name"):
        ws += f" 分支={card['branch_name']}"
    if card.get("project_id"):
        ws += f" 项目={card['project_id']}"
    print(f"  工作树={ws}")
    # FR-P4：声明与事实并排，只做漂移播报，不自动仲裁改写
    fact = card.get("priority")
    if declared is not None:
        want = declared.get("declared_priority")
        mapped = card_priority_tier(int(want)) if want is not None else None
        verdict = "一致" if mapped == fact else f"漂移（卡面 {want} 映射成 {mapped}，看板是 {fact}）"
        print(f"  急迫度 声明={want} → 看板={fact} ⇒ {verdict}")
    else:
        print(f"  急迫度 看板={fact}（本包台账里没有这张卡的派单记录，声明侧无从对照）")
    if card["status"] == "running":
        print(f"  attempt={card['attempt_elapsed_seconds']}s"
              f"/{card['max_runtime_seconds']}s（时钟源={card['attempt_clock']}）"
              f"  总龄={card['total_elapsed_seconds']}s"
              f"  心跳={card['heartbeat_age_seconds']}s前")
        # FR-W3：worker 事实与两张时钟并排，只作展示，不参与任何一条判据
        if card.get("worker_pid") is not None:
            age = card.get("worker_age_seconds")
            print(f"  worker pid={card['worker_pid']}"
                  + (f" 已跑 {age}s" if age is not None else " 起始时刻读不到"))
        flags = [n for n, on in (("停滞", card["stalled"]), ("超预算", card["overrun"]),
                                 ("时钟不可读", card["unmeasured"])) if on]
        if flags:
            print(f"  ⚠ {' · '.join(flags)}")
    if card["status"] == "blocked" and card["block_reason"]:
        print(f"  受阻原因: {card['block_reason']}")
    if card["status"] in ("done", "archived"):
        outcome = card["last_run_outcome"] or "读不到"
        verdict = "未跑成（归档/完成 ≠ 成功）" if card["closed_unfinished"] else "跑完"
        print(f"  末次 run={outcome}  ⇒ {verdict}"
              f"  has_result={card['has_result']}")
        if card["last_run_error"]:
            print(f"  run error: {card['last_run_error']}")
    print(f"  last_event={card['last_event']}  consecutive_failures={card['consecutive_failures']}")


CONTROL_VERBS: dict[str, dict] = {
    # 本地动词名 → hermes kanban 的子命令与参数形状（形状取自 `--help` 当场复算）。
    # shape 决定 argv 拼装：
    #   task_reason 单个 task 走位置参、理由紧跟其后（promote/schedule/block）
    #   bulk        多个 task 一起走位置参，flag 前置（unblock/archive/complete）
    #   single      只准一个 task，flag 前置（reclaim）
    #   pair        一个 task + 一个 profile（reassign）
    #   edge        两个 task 走位置参，顺序即语义：父在前、子在后（link/unlink）
    "start":   {"cmd": "promote",  "shape": "task_reason",
                "zh": "todo/blocked → ready，等派发器起 worker"
                      "（scheduled 卡不吃这个动词，要 resume）"},
    "pause":   {"cmd": "schedule", "shape": "task_reason",
                "zh": "转入 Scheduled（等时间，不是等人放行）"},
    "block":   {"cmd": "block",    "shape": "task_reason", "kind": True,
                "zh": "转入 blocked，需人看"},
    "resume":  {"cmd": "unblock",  "shape": "bulk", "flag": "--reason",
                "zh": "blocked/scheduled → ready（父卡未闭环时回 todo）"},
    "release": {"cmd": "reclaim",  "shape": "single", "flag": "--reason",
                "zh": "释放 worker claim（只动在飞的那次，不改状态声明）"},
    "stop":    {"cmd": "archive",  "shape": "bulk",
                "zh": "归档。本包永不调 --rm：物理删除属人类档，不从派单面暴露"},
    "finish":  {"cmd": "complete", "shape": "bulk",
                "zh": "标记完成（--result/--summary 写交付摘要）"},
    "move":    {"cmd": "reassign", "shape": "pair", "flag": "--reason",
                "zh": "改派到另一个 profile"},
    # 边形状：两个位置参 id（parent child），上游不收理由——顺序由调用方给。
    "link":    {"cmd": "link",   "shape": "edge",
                "zh": "加依赖边：--task 父 --task 子（派发器按边决定取卡顺序）"},
    "unlink":  {"cmd": "unlink", "shape": "edge",
                "zh": "撤依赖边：--task 父 --task 子"},
}


def _control_commands(spec: dict, tasks: list[str], reason: str, args,
                      bin_: str, board_slug: str) -> list[list[str]]:
    """按动词形状拼 argv。永远列表参数、不拼 shell（FR-D4 同一条）。"""
    cmd = [bin_, "kanban", "--board", board_slug, spec["cmd"]]
    shape = spec["shape"]
    flags: list[str] = []
    if reason and spec.get("flag"):
        flags += [spec["flag"], reason]
    if spec.get("kind") and args.block_kind:
        flags += ["--kind", args.block_kind]
    if shape == "bulk":
        if args.result:
            flags += ["--result", _validate_free_text(args.result, REASON_MAX_BYTES,
                                                      "--result")]
        if args.summary:
            flags += ["--summary", _validate_free_text(args.summary, REASON_MAX_BYTES,
                                                       "--summary")]
    if shape == "task_reason":
        if len(tasks) > 1:
            raise Refused(f"{spec['cmd']} 一次一张卡；多张请分别调用"
                          "（避免把后续 id 当成理由文本吃掉）")
        cmd += [tasks[0]] + ([reason] if reason else []) + flags
    elif shape == "bulk":
        cmd += flags + tasks
    elif shape == "single":
        if len(tasks) > 1:
            raise Refused(f"{spec['cmd']} 是单卡动词，一次只准一张（收到 {len(tasks)} 张）")
        cmd += flags + tasks
    elif shape == "pair":
        if len(tasks) > 1:
            raise Refused(f"{spec['cmd']} 是单卡动词，一次只准一张（收到 {len(tasks)} 张）")
        profile = _validate_profile(args.assignee)
        cmd += flags + tasks + [profile]
    elif shape == "edge":
        # 上游 `link`/`unlink` 收两个位置参（parent_id child_id），且**不收理由**——
        # 理由只进本包审计，并当场回显，不静默丢（FR-P3 同一口径）。
        if len(tasks) != 2:
            raise Refused(f"{spec['cmd']} 需要正好两张 --task（第一张=父，第二张=子），"
                          f"收到 {len(tasks)} 张")
        if reason:
            print(f"NOTE: 上游 {spec['cmd']} 不收理由参数，--reason 只落本包审计",
                  file=sys.stderr)
        cmd += tasks
    return [cmd]


def _validate_profile(value: str) -> str:
    """改派目标：形状受控，但**不限于** legion 五角色——现网看板上另有 coder-a 这类
    项目自己的 profile，白名单卡死会把合法改派变成 REFUSED；不在五角色时如实提醒。"""
    profile = (value or "").strip()
    if not PROFILE_RE.fullmatch(profile):
        raise Refused(f"--assignee 须是 profile 名（小写字母开头，字母数字与 _ -，"
                      f"<=32）：'{value}'")
    if profile == "none":
        raise Refused("本包不代理解派（--assignee none），改派请显式给目标 profile")
    if profile not in ASSIGNEES:
        print(f"NOTE: '{profile}' 不在 legion 五角色白名单内，按看板 profile 原样改派",
              file=sys.stderr)
    return profile


def cmd_control(args) -> int:
    """任务卡生命周期控制：把「启动/暂停/恢复/受阻/放行 claim/归档/完成/改派」
    收到一张固定白名单上，每个动词都落审计（FR-D10）。"""
    entry = {"ts": round(time.time(), 3), "stage": "control", "verb": args.verb,
             "client": (args.created_by or "")[:CREATED_BY_MAX_BYTES],
             "board": args.board, "assignee": args.assignee,
             "tasks": None, "title": None, "max_runtime": None, "max_retries": None,
             "body_bytes": 0, "source": "none", "body_sha": "",
             "workspace": None, "declared_priority": None, "board_priority": None,
             "task_id": None, "reason": "", "dry_run": bool(args.dry_run), "rc": None}
    try:
        client = _validate_created_by(args.created_by)
        entry["client"] = client
        board = _resolve_board(args.board)
        if args.verb not in CONTROL_VERBS:
            raise Refused(f"verb 不在白名单: '{args.verb}'（可选: "
                          f"{' '.join(sorted(CONTROL_VERBS))}）")
        spec = CONTROL_VERBS[args.verb]
        tasks = _validate_task_ids(list(args.task))
        entry["tasks"] = tasks
        reason = ""
        if args.reason is not None:
            reason = _validate_free_text(args.reason, REASON_MAX_BYTES, "--reason")
        entry["reason"] = reason
        if spec.get("kind") and args.block_kind and \
                args.block_kind not in BLOCK_KINDS:
            raise Refused(f"--block-kind 须在 {' '.join(BLOCK_KINDS)}")
        cmds = _control_commands(spec, tasks, reason, args,
                                 find_hermes_bin(), board["slug"])
        if args.dry_run:
            for c in cmds:
                print("DRY_RUN", shlex.join(c))
            entry["rc"] = 0
            _audit(entry)
            return 0
        rc = 0
        for c in cmds:
            proc = _run_hermes(c, args.timeout)
            if proc.returncode != 0:
                rc = _emit_failure(proc, f"hermes kanban {spec['cmd']}")
                break
            tid = _parse_task_id(proc.stdout)
            print(f"CONTROL {args.verb}→{spec['cmd']} board={args.board} "
                  f"tasks={'、'.join(tasks)}"
                  + (f" task={tid}" if tid else "")
                  + (f" reason={reason}" if reason else ""))
            entry["task_id"] = tid or entry["task_id"]
        entry["rc"] = rc
        _audit(entry)
        return rc
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        entry["rc"] = EXIT_REFUSED
        _audit(entry)
        return EXIT_REFUSED


def cmd_adjust(args) -> int:
    """任务卡调整：改卡面字段（标题/正文/急迫度/结果/摘要）与改钉模型。

    与 control 同一套白名单与审计；只代理 `hermes kanban edit` 与 `set-model`，
    不直写看板库。急迫度沿用 FR-P3 的同一映射，改完当场回显落点。
    """
    entry = {"ts": round(time.time(), 3), "stage": "adjust", "verb": "edit",
             "client": (args.created_by or "")[:CREATED_BY_MAX_BYTES],
             "board": args.board, "assignee": None,
             "tasks": None, "title": args.title, "max_runtime": None,
             "max_retries": None, "body_bytes": 0, "source": "none", "body_sha": "",
             "workspace": None, "declared_priority": args.priority,
             "board_priority": None, "task_id": None,
             "dry_run": bool(args.dry_run), "rc": None}
    try:
        client = _validate_created_by(args.created_by)
        entry["client"] = client
        board = _resolve_board(args.board)
        tasks = _validate_task_ids(list(args.task))
        if len(tasks) > 1:
            raise Refused("adjust 是单卡动作，一次一张")
        tid = tasks[0]
        entry["tasks"] = tasks
        # 单卡动作：task id 进台账顶层，FR-P4 的「声明」侧才认得出是哪张卡改的
        entry["task_id"] = tid
        body_bytes, entry["source"], entry["body_sha"] = _read_body(args.body,
                                                                   args.body_file)
        entry["body_bytes"] = len(body_bytes)

        fields: list[str] = []
        if args.title is not None:
            fields += ["--title", _validate_title(args.title)]
        if args.priority is not None:
            if not (CARD_PRIORITY_MIN <= args.priority <= CARD_PRIORITY_MAX):
                raise Refused(f"--priority 须在 {CARD_PRIORITY_MIN}..{CARD_PRIORITY_MAX}")
            tier = card_priority_tier(args.priority)
            entry["board_priority"] = tier
            fields += ["--priority", str(tier)]
        for name in ("result", "summary"):
            value = getattr(args, name)
            if value is not None:
                fields += [f"--{name}",
                           _validate_free_text(value, REASON_MAX_BYTES, f"--{name}")]
        model_cmd: list[str] = []
        if args.model is not None:
            model = _validate_free_text(args.model, 96, "--model")
            model_cmd = [find_hermes_bin(), "kanban", "--board", board["slug"],
                         "set-model", tid, model]
            if args.provider:
                model_cmd += ["--provider",
                              _validate_free_text(args.provider, 64, "--provider")]
        if not fields and not body_bytes and not model_cmd:
            raise Refused("没有任何要调整的字段（--title/--body/--body-file/--priority/"
                          "--result/--summary/--model 至少给一个）")
        edit_cmd = ([find_hermes_bin(), "kanban", "--board", board["slug"], "edit", tid]
                    + fields)
        if args.dry_run:
            print("DRY_RUN", shlex.join(edit_cmd
                                        + (["--body-file", "<临时文件>"]
                                           if body_bytes else [])))
            if model_cmd:
                print("DRY_RUN", shlex.join(model_cmd))
            _echo_priority(args.priority, entry["board_priority"])
            entry["rc"] = 0
            _audit(entry)
            return 0
        tmp = None
        try:
            if body_bytes:
                fd, tmp = tempfile.mkstemp(prefix="hermes_dispatch_body.")
                with os.fdopen(fd, "wb") as fh:
                    fh.write(body_bytes)
                edit_cmd += ["--body-file", tmp]
            rc = 0
            proc = _run_hermes(edit_cmd, args.timeout)
            if proc.returncode != 0:
                rc = _emit_failure(proc, "hermes kanban edit")
            else:
                print(f"ADJUSTED task={tid} board={args.board} "
                      f"fields={_adjust_field_names(args, bool(body_bytes))}")
                _echo_priority(args.priority, entry["board_priority"])
                if model_cmd:
                    p2 = _run_hermes(model_cmd, args.timeout)
                    if p2.returncode != 0:
                        rc = _emit_failure(p2, "hermes kanban set-model")
                    else:
                        print(f"MODEL task={tid} 已按 --model 重钉（下一次 dispatch 起效）")
            entry["rc"] = rc
            _audit(entry)
            return rc
        finally:
            if tmp:
                os.unlink(tmp)
    except Refused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        entry["rc"] = EXIT_REFUSED
        _audit(entry)
        return EXIT_REFUSED


def _adjust_field_names(args, has_body: bool) -> str:
    """把这次调整动了哪些字段说出来——审计里只有哈希，回显要能对上「改了哪几栏」。"""
    touched = []
    if args.title is not None:
        touched.append("title")
    if has_body:
        touched.append("body")
    for name in ("priority", "result", "summary", "model"):
        if getattr(args, name) is not None:
            touched.append(name)
    return "、".join(touched)


def cmd_status(args) -> int:
    boards = kanban.discover_boards()
    if args.board:
        boards = [b for b in boards if b["slug"] == args.board]
        if not boards:
            print(f"NOT_FOUND: 看板 '{args.board}' 不存在或读不到", file=sys.stderr)
            return 1
    if not boards:
        print("NOT_FOUND: 没有可读的看板库（HERMES_HOME 指对了吗）", file=sys.stderr)
        return 1
    if args.card:
        for b in boards:
            card = kanban.find_card(b, args.card, full_paths=args.full_paths)
            if card is not None:
                if args.json:
                    declared = _declared_priority_record(args.card)
                    print(json.dumps({**card, "board": b["slug"],
                                      "declared": declared},
                                     ensure_ascii=False, indent=1))
                else:
                    print()
                    _print_card(b["slug"], card,
                                _declared_priority_record(args.card))
                return 0
        print(f"NOT_FOUND: 卡 '{args.card}' 在这些板里都查不到"
              f"（{'、'.join(b['slug'] for b in boards)}）", file=sys.stderr)
        return 1
    snaps = [kanban.board_snapshot(b, full_paths=args.full_paths) for b in boards]
    print(json.dumps(snaps, ensure_ascii=False, indent=1, default=str)
          if args.json else kanban.render(snaps))
    return 0


def _add_common(p, board_required: bool = True) -> None:
    """各子命令共用的出口位：board / created-by / timeout / dry-run（同一套审计口径）。"""
    p.add_argument("--board", required=board_required,
                   help="看板 slug（须已存在于 HERMES_HOME）")
    p.add_argument("--created-by", default="hermes-agent", dest="created_by",
                   help=f"审计与卡片上的派单方标识（单行，<= {CREATED_BY_MAX_BYTES} 字节）")
    p.add_argument("--timeout", type=int, default=120,
                   help="等 hermes 返回的上限秒（默认 120）")
    p.add_argument("--dry-run", action="store_true", dest="dry_run",
                   help="只打印将执行的命令，不改动看板")


def build_parser() -> argparse.ArgumentParser:
    ap = _Parser(prog="hermes-dispatch",
                 description="任务卡下发、控制、调整与执行情况查看"
                             "（docs/14 与 docs/18 需求）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("submit", help="在指定看板创建一张任务卡（白名单校验+审计）")
    _add_common(p)
    p.add_argument("--assignee", required=True, help=f"五个项目角色之一: {' '.join(ASSIGNEES)}")
    p.add_argument("--title", required=True, help=f"单行标题，<= {TITLE_MAX_BYTES} 字节")
    p.add_argument("--body", default=None, help=f"卡片正文（<= {BODY_MAX_BYTES} 字节）")
    p.add_argument("--body-file", default=None, help="卡片正文文件（与 --body 互斥）")
    p.add_argument("--workspace", default=None,
                   help="scratch | worktree | worktree:<path> | dir:<path>；"
                        "不给则沿用看板 default_workdir（缺省行为未变）")
    p.add_argument("--branch", default=None,
                   help="工作树分支名，只与 worktree / worktree:<path> 搭配")
    p.add_argument("--project", default=None,
                   help="关联项目 id 或 slug，把工作树钉到该项目主仓与确定分支")
    p.add_argument("--priority", type=int, default=None,
                   help=f"卡面急迫度 {CARD_PRIORITY_MIN}..{CARD_PRIORITY_MAX}；"
                        "按映射压成看板 tiebreaker 后透传")
    p.add_argument("--parent", action="append", default=[],
                   help=f"父卡 id，可重复（最多 {PARENT_MAX} 个）")
    p.add_argument("--max-runtime", type=int, default=RUNTIME_DEFAULT, dest="max_runtime",
                   help=f"每任务时限秒（{RUNTIME_MIN}..{RUNTIME_MAX}，默认 {RUNTIME_DEFAULT}）")
    p.add_argument("--max-retries", type=int, default=RETRY_DEFAULT, dest="max_retries",
                   help=f"连续失败熔断次数（{RETRY_MIN}..{RETRY_MAX}，默认 {RETRY_DEFAULT}）")

    c = sub.add_parser("control",
                       help="任务卡生命周期控制（动词白名单，不代理其它 hermes 子命令）")
    _add_common(c)
    c.add_argument("verb", choices=sorted(CONTROL_VERBS),
                   help="；".join(f"{k}={v['zh']}" for k, v in CONTROL_VERBS.items()))
    c.add_argument("--task", action="append", default=[],
                   help=f"任务 id，可重复（bulk 类动词一次最多 {TASK_IDS_MAX} 张）")
    c.add_argument("--reason", default=None,
                   help=f"操作理由（单行，<= {REASON_MAX_BYTES} 字节，记进事件/评论）")
    c.add_argument("--assignee", default=None,
                   help="move 的目标 profile（不限于五角色，越界只提醒不拒）")
    c.add_argument("--block-kind", default=None, dest="block_kind",
                   choices=list(BLOCK_KINDS), help="block 的理由类型")
    c.add_argument("--result", default=None, help="finish 的交付摘要")
    c.add_argument("--summary", default=None, help="finish 的结构化交接摘要")

    a = sub.add_parser("adjust", help="调整单张卡的字段（edit / set-model）")
    _add_common(a)
    a.add_argument("--task", action="append", default=[], help="任务 id（一次一张）")
    a.add_argument("--title", default=None, help=f"替换标题，<= {TITLE_MAX_BYTES} 字节")
    a.add_argument("--body", default=None, help=f"替换正文（<= {BODY_MAX_BYTES} 字节）")
    a.add_argument("--body-file", default=None, help="正文文件（与 --body 互斥）")
    a.add_argument("--priority", type=int, default=None,
                   help=f"替换卡面急迫度 {CARD_PRIORITY_MIN}..{CARD_PRIORITY_MAX}"
                        "（沿用同一映射）")
    a.add_argument("--result", default=None, help="回填结果文本（done 卡）")
    a.add_argument("--summary", default=None, help="回填交接摘要")
    a.add_argument("--model", default=None,
                   help="钉住的模型名；'none' 由 hermes 侧解释为清除钉法")
    a.add_argument("--provider", default=None, help="--model 所属 provider")

    q = sub.add_parser("status", help="查看执行情况（单卡或整板，只读）")
    q.add_argument("--board", default="", help="只看这一张看板（slug），缺省全部")
    q.add_argument("--card", default="", help="按 task id 直查一张卡")
    q.add_argument("--json", action="store_true", help="输出结构化 JSON")
    q.add_argument("--full-paths", action="store_true", dest="full_paths",
                   help="工作树读数出全路径（默认只出末段）")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "submit":
        return cmd_submit(args)
    if args.cmd == "control":
        return cmd_control(args)
    if args.cmd == "adjust":
        return cmd_adjust(args)
    return cmd_status(args)


if __name__ == "__main__":
    sys.exit(main())
