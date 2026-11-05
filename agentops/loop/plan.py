"""任务卡状态机与工单生成（纯逻辑，无 ROS）。

为什么需要
    `doc/08` 的台账是**事后记录**：谁做了什么、什么时候做完。它回答不了
    “下一步该做哪张卡、这张卡改哪些路径、验收是什么”。没有这一步，Agent 的
    “自主迭代”实际是“想到什么改什么”，返工率无法度量。

设计
    * 卡是真源 `backlog.yaml`（人工维护，带注释）；本模块只读 + 生成工单 +
      原子改单行状态（保留注释）。
    * 状态机 `backlog→planned→in_progress→review→done`，`blocked` 任意态可达，
      回 `backlog` 必须带 note（否则“卡住了”会变成无声消失）。
    * 选卡顺序：风险升序（auto→confirm→human）→ 优先级降序 → id。
      “先做低风险”不是口味问题：高风险卡缺审批时会把整条流水线堵死。
      默认上限 `max_risk="confirm"`——human 级不参与自动选卡，只由 `--next`
      以“在等审批”的形式出声（见 `select_next`）。
"""
import argparse
import json
import os
import re
import sys

from agentops import paths

BACKLOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backlog.yaml")
SCHEMA = os.path.join(paths.WS, "agentops", "schemas", "backlog.json")

STATUSES = ("backlog", "planned", "in_progress", "review", "done", "blocked")
RISK_ORDER = {"auto": 0, "confirm": 1, "human": 2}
# human 卡离开队列（开工/评审/收口）就必须带真签字锚点；backlog/planned 允许待批。
HUMAN_SIGNED_OFF_STATES = ("in_progress", "review", "done")
REQUIRED_FIELDS = ("objective", "inputs", "constraints", "acceptance", "evidence")
TRANSITIONS = {
    "backlog": {"planned", "blocked"},
    "planned": {"in_progress", "blocked"},
    "in_progress": {"review", "blocked"},
    "review": {"done", "in_progress", "blocked"},
    "blocked": {"backlog"},
    "done": set(),
}


def _duplicate_root_keys(path):
    """扫顶格键找重复。PyYAML 对重复键不报错，后者**静默覆盖**前者 ⇒ 台账当场只剩最后几张卡。

    真实事故（2026-11-05，HC-32）：往 legion-backlog.yaml 追加卡片时把 yaml.dump 的
    整份文档拼在文件尾部，多出一个顶格 `tasks:`，28 张卡瞬间被 2 张遮蔽。
    """
    keys = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                hit = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)[ \t]*:(?:[ \t]|$)", line)
                if hit:
                    keys.append(hit.group(1))
    except OSError:
        return []
    return sorted({k for k in keys if keys.count(k) > 1})


def load(path=None):
    """读卡库：现场 `backlog.yaml` 优先，缺失时回退入库模板（`HC-09`）。"""
    resolved = path or BACKLOG
    data = paths.load_yaml_with_example(resolved, "BACKLOG")
    if os.path.isfile(resolved):
        dup = _duplicate_root_keys(resolved)
        if dup:
            raise ValueError(f"卡库顶格键重复（后者覆盖前者，卡会无声消失）: {dup}")
    validate(data)
    return data


def validate(data):
    """schema + 引用完整性 + 人审约束；任何一条不满足都直接抛。"""
    with open(SCHEMA, encoding="utf-8") as fh:
        schema = json.load(fh)
    paths.validate(data, schema, "backlog")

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
        # 判据是「有没有真锚点」而非「有没有写字」：none / pending_* 这类占位串
        # 非空，若只查空串等于机器可以给自己发空批文把 human 卡推上工。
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


def select_next(data, max_risk="confirm"):
    """下一张可开工的卡；没有则返回 None（不抛，调用方决定是“收工”还是报错）。

    `max_risk` 是自动闭环的风险上限，与中枢 v2 同口径：human 级卡机器没有签字
    资格，派出去只会在 guard 处被 denied，白白烧掉一轮推理。
    """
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


def waiting_cards(data, max_risk="confirm"):
    """被风险上限挡下、在等人类审批的卡。

    没有可开工卡时调用方要用它出声，否则 `NO_TASK` 会被读成「活干完了」——
    而真实状态是「卡在那里等签字」。
    """
    return [t for t in data["tasks"]
            if t["status"] in ("backlog", "planned")
            and RISK_ORDER[t["risk_level"]] > RISK_ORDER[max_risk]]


def work_order(task):
    """生成工单 markdown；缺 acceptance/evidence 直接拒绝（不能只写“做完它”）。"""
    missing = [f for f in REQUIRED_FIELDS if not task.get(f)]
    if missing:
        raise ValueError(f"{task['id']} 缺交接字段: {missing}（评审者应直接退回）")
    lines = [
        f"# 工单 {task['id']}: {task['objective']}",
        "",
        f"- 状态: `{task['status']}` · 风险: `{task['risk_level']}` · "
        f"负责人: `{task['owner']}` · 审批: `{task['approval']}`",
        f"- 技能: `{task.get('skill', '-')}`",
        "",
        "## 1. 目标（objective）",
        task["objective"],
        "",
        "## 2. 输入（inputs）",
    ]
    lines += [f"- {item}" for item in task["inputs"]]
    lines += ["", "## 3. 约束（constraints）"]
    lines += [f"- {item}" for item in task["constraints"]]
    lines += ["", "## 4. 验收（acceptance，评审者按此判 PASS）"]
    lines += [f"- {item}" for item in task["acceptance"]]
    lines += ["", "## 5. 证据（evidence，必须能复算）"]
    lines += [f"- {item}" for item in task["evidence"]]
    lines += ["", "## 6. 允许改动的路径（超出即越权）"]
    lines += [f"- `{item}`" for item in task["allowed_paths"]]
    if task["depends_on"]:
        lines += ["", f"## 7. 依赖\n- {', '.join(task['depends_on'])}"]
    lines += [
        "",
        "## 8. 执行口径（固定，不随卡变）",
        "- 开工前：`python3 -m agentops.loop.plan --check`；确认卡状态是 planned。",
        "- 改完：`python3 -m agentops.guard --base origin/master`（human 级按提示补 trailer）。",
        "- 门禁：`bash ci/static.sh`；涉及集成层时在容器内 `make gate`。",
        "- 记录：`python3 -m agentops.runs --record {id} ok|failed --note ...`。".format(
            id=task["id"]),
        "- 禁止：放宽/删除用例、关闸、改安全阈值、新增 MCP server、让 Agent 喷放。",
        "",
    ]
    return "\n".join(lines)


def order_dir():
    return os.path.join(paths.TEAM_DIR, "orders")


def write_order(task, directory=None):
    directory = directory or order_dir()
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, f"{task['id']}.md")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(work_order(task))
    os.replace(tmp, path)
    return path


def set_status(path, task_id, new_status, note=""):
    """只改一行 status，保留 yaml 注释（整份重写会丢掉这里的边界说明）。"""
    if new_status not in STATUSES:
        raise ValueError(f"未知状态: {new_status}")
    text = paths.read_text(path)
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
        # 落地前回读校验：状态机合法不代表契约还成立（human 卡没有 signoff 就是不合格），
        # 写坏了要让整次 --set 当场失败并回滚，而不是留一份让下游每个读者都硬失败的台账。
        load(tmp)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, path)
    return current, new_status


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent 迭代任务卡")
    parser.add_argument("--file", default=BACKLOG)
    parser.add_argument("--check", action="store_true", help="校验契约与依赖")
    parser.add_argument("--next", action="store_true", help="选下一张卡并生成工单")
    parser.add_argument("--list", action="store_true", help="列出全部卡")
    parser.add_argument("--order", metavar="ID", help="为指定卡生成工单")
    parser.add_argument("--set", metavar="ID:STATUS", help="推进状态（保留注释）")
    parser.add_argument("--note", default="")
    args = parser.parse_args(argv)

    try:
        data = load(args.file)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"BACKLOG_ERROR: {exc}", file=sys.stderr)
        return 3
    # 回退补空位是对的（HC-09），但 verdict 必须说出它校验的是哪一份：
    # 现场台账缺位时用演练模板顶上并报 BACKLOG_OK，读命令的人会当成"卡全绿"。
    template_only = not os.path.exists(args.file or BACKLOG)
    if args.check:
        counts = {}
        for task in data["tasks"]:
            counts[task["status"]] = counts.get(task["status"], 0) + 1
        if template_only:
            print("BACKLOG_TEMPLATE_NOT_LIVE: 校验的是演练模板 "
                  f"{paths.rel(paths.example_path(args.file or BACKLOG))}，"
                  f"不是现场台账（tasks={len(data['tasks'])}）；"
                  "框架跨项目卡真源: --file agentops/loop/legion-backlog.yaml，"
                  f"项目现场起步: cp {paths.rel(paths.example_path(BACKLOG))} "
                  f"{paths.rel(BACKLOG)}")
            return 4
        print(f"BACKLOG_OK tasks={len(data['tasks'])} "
              f"status={dict(sorted(counts.items()))}")
        return 0
    if args.list:
        for task in data["tasks"]:
            print(f"{task['id']}  {task['status']:<11} {task['risk_level']:<8} "
                  f"{task['owner']:<11} {task['objective']}")
        return 0
    if args.next:
        task = select_next(data)
        if task is None:
            waiting = waiting_cards(data)
            if waiting:
                print("NO_TASK：没有可自动开工的卡；以下 human 级卡在等审批："
                      + ", ".join(f"{t['id']}({t['risk_level']})" for t in waiting))
                return 0
            print("NO_TASK：没有可开工的卡（全部 done / blocked / 依赖未满足）")
            return 0
        path = write_order(task)
        print(f"NEXT_TASK id={task['id']} order={paths.rel(path)}")
        return 0
    if args.order:
        task = next((t for t in data["tasks"] if t["id"] == args.order), None)
        if task is None:
            print(f"ERROR: 没有任务 {args.order}", file=sys.stderr)
            return 3
        path = write_order(task)
        print(f"ORDER {paths.rel(path)}")
        return 0
    if args.set:
        if ":" not in args.set:
            print("ERROR: --set 形如 AG-01:planned", file=sys.stderr)
            return 3
        task_id, status = args.set.split(":", 1)
        old, new = set_status(args.file, task_id, status, args.note)
        print(f"STATUS {task_id} {old} -> {new}")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
