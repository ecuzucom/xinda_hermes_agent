"""任务卡状态机与工单生成（项目无关版，移植自 agentops/loop/plan.py）。

口径不变：
    * 卡是真源 backlog.yaml（带注释）；本模块只读 + 生成工单 + 原子改单行状态；
    * 状态机 backlog→planned→in_progress→review→done，blocked 任意态可达，
      回 backlog 必须带 note；
    * 选卡顺序：风险升序（auto→confirm→human）→ 优先级降序 → id。
全自动闭环差异：select_next 默认只选 auto/confirm（human 卡机器没有签字资格，
      选了也只会在 guard 处 denied，白白烧一轮推理）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

from agentops_hub import util

STATUSES = ("backlog", "planned", "in_progress", "review", "done", "blocked")
RISK_ORDER = {"auto": 0, "confirm": 1, "human": 2}
# human 卡离开队列（开工/评审/收口）就必须带真签字锚点；backlog/planned 允许待批。
HUMAN_SIGNED_OFF_STATES = ("in_progress", "review", "done")
REQUIRED_FIELDS = ("objective", "inputs", "constraints", "acceptance", "evidence")
# 瞬时故障（超时/限流/鉴权/网络）重排上限：达此值后由 loop 置 blocked，
# 既不会一次抖动就永久卡死，也不会无限重试烧推理额度。
MAX_RETRY = 2
TRANSITIONS = {
    "backlog": {"planned", "blocked"},
    "planned": {"in_progress", "blocked"},
    # in_progress→planned：瞬时故障可重排回队（受 MAX_RETRY 约束），不再只能→blocked
    "in_progress": {"review", "blocked", "planned"},
    "review": {"done", "in_progress", "blocked"},
    "blocked": {"backlog"},
    "done": set(),
}


def load(path: str) -> dict:
    data = util.load_yaml(path)
    validate(data)
    return data


# v1 战役方言独有的文件级字段：v2 顶层 `additionalProperties: false` 会把它判成
# 多余属性。报错原文只说 `('scope' was unexpected)`，看不出这是方言相撞（教训 `HC-14`），
# 所以在这里补一句归因——只认这张表、只认文件级（`@ <root>`），未知键与卡级字段都不加提示，
# 免得提示沦为一条谁都不读的固定后缀。
V1_ONLY_TOP_KEYS = ("scope",)
ROOT_LEVEL = re.compile(r"@ <root>: .*Additional properties are not allowed "
                        r"\('([A-Za-z_][A-Za-z0-9_]*)' was unexpected\)")


def _dialect_hint(message: str) -> str:
    match = ROOT_LEVEL.search(message)
    if not match or match.group(1) not in V1_ONLY_TOP_KEYS:
        return ""
    return (f" —— 方言冲突：`{match.group(1)}` 是 v1 战役方言的文件级必填，"
            "v2 中枢卡库请把它换成 `project: <id>`"
            "（口径见 docs/02-card-schema.md §0 第 4 条；放宽 v2 顶层属方言裁定，"
            "risk=human，不要改 schemas/backlog.json）")


def validate(data: dict) -> bool:
    try:
        util.validate(data, util.load_schema("backlog.json"), "backlog")
    except ValueError as exc:
        raise ValueError(f"{exc}{_dialect_hint(str(exc))}") from exc
    tasks = data["tasks"]
    ids = [t["id"] for t in tasks]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        raise ValueError(f"任务 id 重复: {dup}")
    known = set(ids)
    for task in tasks:
        missing = [d for d in task["depends_on"] if d not in known]
        if missing:
            raise ValueError(f"{task['id']} 依赖不存在: {missing}")
        if task["risk_level"] == "human" and not task["approval"].strip():
            raise ValueError(f"{task['id']} 是 human 级，approval 不能为空")
        # 与 v1 同口径：判据是「有没有真锚点」而非「有没有写字」，
        # 否则 `none` / `pending_*` 这类占位串就成了机器给自己发的空批文。
        if task["risk_level"] == "human" \
                and task["status"] in HUMAN_SIGNED_OFF_STATES \
                and "signoff" not in task["approval"]:
            raise ValueError(
                f"{task['id']} 是 human 级且已进到 {task['status']}，"
                "approval 必须带 signoff 锚点——机器没有替人签字的资格")
    _assert_acyclic(tasks)
    return True


def _assert_acyclic(tasks):
    graph = {t["id"]: list(t["depends_on"]) for t in tasks}
    state = {}

    def visit(node, stack):
        if state.get(node) == "done":
            return
        if state.get(node) == "visiting":
            raise ValueError(f"任务依赖成环: {' -> '.join(stack + [node])}")
        state[node] = "visiting"
        for nxt in graph.get(node, []):
            visit(nxt, stack + [node])
        state[node] = "done"

    for node in graph:
        visit(node, [])


def select_next(data: dict, max_risk: str = "confirm"):
    """下一张可开工的卡；没有则 None。max_risk 限定自动闭环的风险上限。"""
    done = {t["id"] for t in data["tasks"] if t["status"] == "done"}
    candidates = []
    for task in data["tasks"]:
        if task["status"] not in ("backlog", "planned"):
            continue
        if RISK_ORDER[task["risk_level"]] > RISK_ORDER[max_risk]:
            continue
        if any(dep not in done for dep in task["depends_on"]):
            continue
        candidates.append(task)
    candidates.sort(key=lambda t: (RISK_ORDER[t["risk_level"]],
                                   -int(t.get("priority", 0)), t["id"]))
    return candidates[0] if candidates else None


def work_order(task: dict, project=None) -> str:
    """生成工单 markdown；缺 acceptance/evidence 直接拒绝。"""
    missing = [f for f in REQUIRED_FIELDS if not task.get(f)]
    if missing:
        raise ValueError(f"{task['id']} 缺交接字段: {missing}")
    lines = [
        f"# 工单 {task['id']}: {task['objective']}",
        "",
        f"- 风险: `{task['risk_level']}` · 负责人: `{task['owner']}`",
        "",
        "## 1. 目标（objective）",
        task["objective"],
        "",
        "## 2. 输入（inputs）",
    ]
    lines += [f"- {item}" for item in task["inputs"]]
    lines += ["", "## 3. 约束（constraints）"]
    lines += [f"- {item}" for item in task["constraints"]]
    lines += ["", "## 4. 验收（acceptance，门禁按此判 PASS）"]
    lines += [f"- {item}" for item in task["acceptance"]]
    lines += ["", "## 5. 证据（evidence，必须能复算）"]
    lines += [f"- {item}" for item in task["evidence"]]
    lines += ["", "## 6. 允许改动的路径（超出即越权，guard 会拒绝合并）"]
    lines += [f"- `{item}`" for item in task["allowed_paths"]]
    lines += [
        "",
        "## 7. 执行口径（固定，不随卡变）",
        "- 你工作在 git worktree 隔离分支里，直接改文件即可，不要自己 commit/push。",
        "- 只改第 6 节列出的路径；禁止放宽/删除用例、改安全阈值、改守卫策略。",
        "- 禁止新增 MCP server、禁止触碰机器人运动/灭火联锁代码。",
        "- 完成后输出一行 SUMMARY: <一句话说明改了什么>。",
        "",
    ]
    return "\n".join(lines)


def write_order(task: dict, directory: str, project=None) -> str:
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{task['id']}.md")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(work_order(task, project))
    os.replace(tmp, path)
    return path


def set_status(path: str, task_id: str, new_status: str, note: str = ""):
    """只改一行 status，保留 yaml 注释（整份重写会丢掉边界说明）。"""
    if new_status not in STATUSES:
        raise ValueError(f"未知状态: {new_status}")
    text = util.read_text(path)
    lines = text.splitlines(keepends=True)
    start = None
    for idx, line in enumerate(lines):
        if re.match(rf"^  - id: {re.escape(task_id)}\s*$", line):
            start = idx
            break
    if start is None:
        raise ValueError(f"找不到任务 {task_id}")
    end = len(lines)
    for idx in range(start + 1, len(lines)):
        if re.match(r"^  - id: ", lines[idx]):
            end = idx
            break
    current = None
    status_idx = None
    for idx in range(start, end):
        m = re.match(r"^    status: (\w+)\s*$", lines[idx])
        if m:
            current = m.group(1)
            status_idx = idx
            break
    if status_idx is None:
        raise ValueError(f"{task_id} 没有 status 行")
    if new_status not in TRANSITIONS.get(current, set()):
        raise ValueError(f"{task_id} 不允许 {current} → {new_status}")
    if new_status == "blocked" and not note.strip():
        raise ValueError("进入 blocked 必须写 note（卡住的原因/解除条件）")
    lines[status_idx] = f"    status: {new_status}\n"
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    try:
        # 落地前回读校验（与 v1 同）：状态转移合法不等于契约成立，写坏了要当场回滚，
        # 不能留一份让下游每个读者都硬失败的台账。
        load(tmp)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, path)
    return current, new_status


def _task_span(lines, task_id):
    """返回任务块在 lines 中的 [start, end) 行区间（以 `  - id:` 为界）。"""
    start = None
    for idx, line in enumerate(lines):
        if re.match(rf"^  - id: {re.escape(task_id)}\s*$", line):
            start = idx
            break
    if start is None:
        raise ValueError(f"找不到任务 {task_id}")
    end = len(lines)
    for idx in range(start + 1, len(lines)):
        if re.match(r"^  - id: ", lines[idx]):
            end = idx
            break
    return start, end


def _atomic_write(path, lines):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    os.replace(tmp, path)


def retry_count(path: str, task_id: str) -> int:
    """读当前重排次数（无该行则为 0）。"""
    lines = util.read_text(path).splitlines(keepends=True)
    start, end = _task_span(lines, task_id)
    for idx in range(start, end):
        m = re.match(r"^    retry_count: (\d+)\s*$", lines[idx])
        if m:
            return int(m.group(1))
    return 0


def _bump_retry_count(path: str, task_id: str, new_count: int) -> None:
    """写 retry_count：有则改，无则插到本任务 status 行之后（保留注释）。"""
    lines = util.read_text(path).splitlines(keepends=True)
    start, end = _task_span(lines, task_id)
    for idx in range(start, end):
        if re.match(r"^    retry_count: \d+\s*$", lines[idx]):
            lines[idx] = f"    retry_count: {new_count}\n"
            _atomic_write(path, lines)
            return
    for idx in range(start, end):
        if re.match(r"^    status: \w+\s*$", lines[idx]):
            lines.insert(idx + 1, f"    retry_count: {new_count}\n")
            _atomic_write(path, lines)
            return
    raise ValueError(f"{task_id} 没有 status 行，无法写 retry_count")


def _task_status(lines, task_id):
    start, end = _task_span(lines, task_id)
    for idx in range(start, end):
        m = re.match(r"^    status: (\w+)\s*$", lines[idx])
        if m:
            return m.group(1)
    raise ValueError(f"{task_id} 没有 status 行")


def requeue_transient(path: str, task_id: str, note: str = "",
                      max_retry: int = MAX_RETRY) -> str:
    """瞬时故障重排：未超上限则回到 planned 并 +1 retry_count。

    卡可能已是 planned（上轮重排后本轮再次瞬时失败），此时只计数不改状态，
    避免 planned→planned 的非法自转移。

    返回 "retry"（已重排回队，下轮重试）或 "exhausted"（达上限，调用方应置 blocked）。
    """
    cur = retry_count(path, task_id)
    if cur >= max_retry:
        return "exhausted"
    _bump_retry_count(path, task_id, cur + 1)
    if _task_status(util.read_text(path).splitlines(keepends=True), task_id) != "planned":
        set_status(path, task_id, "planned",
                   note=f"transient retry {cur + 1}/{max_retry}: {note[:200]}")
    return "retry"


def main(argv=None):
    parser = argparse.ArgumentParser(description="agentops_hub 迭代任务卡")
    parser.add_argument("--file", required=True)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--next", action="store_true")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--set", metavar="ID:STATUS")
    parser.add_argument("--note", default="")
    args = parser.parse_args(argv)
    data = load(args.file)
    if args.check:
        counts = {}
        for task in data["tasks"]:
            counts[task["status"]] = counts.get(task["status"], 0) + 1
        print(f"BACKLOG_OK tasks={len(data['tasks'])} "
              f"status={dict(sorted(counts.items()))}")
        return 0
    if args.list:
        for t in data["tasks"]:
            print(f"{t['id']:<16} {t['status']:<12} {t['risk_level']:<8} "
                  f"{t['objective']}")
        return 0
    if args.next:
        task = select_next(data)
        print(json.dumps(task, ensure_ascii=False, indent=2) if task
              else "BACKLOG_EMPTY")
        return 0
    if args.set:
        try:
            util.require_explicit_hub("plan --set（写台账状态）")
        except util.HubRootUnpinned as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 4
        tid, status = args.set.split(":", 1)
        old, new = set_status(args.file, tid, status, args.note)
        print(f"STATUS {tid}: {old} -> {new}")
        return 0
    parser.print_help()
    return 3


if __name__ == "__main__":
    sys.exit(main())