"""遥测采集 + 经验蒸馏：把运行事实变成可排卡的教训候选。

两条通路（自动降级，不阻塞闭环）：
    1. LLM 蒸馏：hermes -z 无头调用（Ollama qwen3.5:9b-64k），输入遥测尾部 +
       失败记录，输出结构化 JSON 候选；GPU 被 vLLM 占用/模型不可用时自然失败。
    2. 启发式兜底：failed/rolled_back 运行记录直接映射为候选（症状=任务目标，
       根因=门禁 stderr 尾部），零推理成本，保证闭环永远有输入。
候选只是"线索"；进正式教训库必须先有回归用例钉住（lessons.promote）。
"""
from __future__ import annotations

import json
import os
import re

from agentops_hub import lessons, runs, util

TAIL_BYTES = 32 * 1024
MAX_CANDIDATES_PER_RUN = 5

DISTILL_PROMPT = """你是 Agent 运维复盘专家。下面是机器狗项目最近的运行遥测与失败记录。
请提取最多 {n} 条"可被回归用例钉住"的经验教训，只输出 JSON 数组，不要其他文字。
每条格式：{{"symptom": "一句话症状", "root_cause": "一句话根因", "fix": "一句话修法", "scope": "涉及路径前缀"}}
要求：结论必须能从给定材料推出，禁止编造；没有值得提取的就输出 []。

== 失败/回退记录 ==
{failures}

== 遥测尾部 ==
{telemetry}
"""


def tail_file(path: str, limit: int = TAIL_BYTES) -> str:
    if not os.path.exists(path):
        return ""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def collect(proj) -> dict:
    """采集一个项目的运行事实；缺文件按空处理（现场日志本来就可能没有）。"""
    telemetry = {}
    for src in proj.telemetry:
        text = tail_file(src)
        if text:
            telemetry[src] = text[-8000:]
    rows = runs.read_runs(proj.id)
    # dry-run 记录不是运行事实，不得回流成教训候选（防止演练自喂闭环）
    failures = [r for r in rows
                if r.get("outcome") in ("failed", "rolled_back", "denied")
                and not r.get("dry_run")
                # 教训卡自身失败不回流(防自激振荡); 无门禁输出的空转不产生候选
                and not str(r.get("task", "")).startswith("T-LC-")
                and (r.get("gates") or r.get("outcome") == "denied")][-10:]
    return {"telemetry": telemetry, "failures": failures}


def _parse_json_array(text: str):
    """从模型输出里抠出最后一个 JSON 数组（容忍前后废话/代码围栏）。"""
    blocks = re.findall(r"\[[\s\S]*?\]", text or "")
    for block in reversed(blocks):
        try:
            data = json.loads(block)
            if isinstance(data, list):
                return data
        except ValueError:
            continue
    return None


def heuristic_candidates(facts: dict) -> list:
    out = []
    for row in facts["failures"]:
        if row.get("outcome") == "denied":
            out.append({
                "symptom": f"任务 {row['task']} 的改动被守卫拒绝",
                "root_cause": (row.get("note") or "触碰 human 级路径或缺审批锚点")[:300],
                "fix": "把该约束写进任务卡 constraints，排卡时避开受保护路径",
                "scope": "agentops",
            })
        else:
            gates = row.get("gates") or []
            stderr = ""
            for g in gates:
                if isinstance(g, dict) and g.get("exit") not in (0, None):
                    stderr = (g.get("stderr") or g.get("stdout") or "")[-300:]
                    break
            out.append({
                "symptom": f"任务 {row['task']} 门禁未通过（{row['outcome']}）",
                "root_cause": (stderr or row.get("note") or "见运行记录")[:300],
                "fix": "复跑失败门禁定位问题，补回归用例后再排卡",
                "scope": "gates",
            })
    return out


def distill(proj, facts: dict, use_llm: bool = True) -> int:
    """LLM 蒸馏优先，失败降级启发式；返回新增候选数。"""
    cands = []
    if use_llm and proj.agent_cmd and (facts["failures"] or facts["telemetry"]):
        prompt = DISTILL_PROMPT.format(
            n=MAX_CANDIDATES_PER_RUN,
            failures=json.dumps(facts["failures"], ensure_ascii=False)[-6000:],
            telemetry=json.dumps(facts["telemetry"], ensure_ascii=False)[-12000:])
        cmd = [part.replace("{prompt}", prompt) for part in proj.agent_cmd
               if part != "--yolo"]  # 蒸馏是只读任务，不需要自动批准
        result = util.run_cmd(cmd, cwd=proj.repo, timeout=600)
        if result["exit"] == 0:
            parsed = _parse_json_array(result["stdout"])
            if parsed is not None:
                cands = [c for c in parsed
                         if isinstance(c, dict) and c.get("symptom")
                         and c.get("root_cause") and c.get("fix")]
    if not cands:
        cands = heuristic_candidates(facts)
    added = 0
    for cand in cands[:MAX_CANDIDATES_PER_RUN]:
        if lessons.add_candidate(proj.id, cand):
            added += 1
    return added


def card_from_candidate(cand: dict) -> dict:
    """候选 → "补回归用例"任务卡：用例合并后候选才有资格晋升正式库。"""
    key = cand["key"]
    return {
        "id": f"T-LC-{key}",
        "objective": f"补回归用例钉住教训候选 {key}: {cand['symptom'][:60]}",
        "status": "backlog",
        "risk_level": "auto",
        "owner": "agentops-loop",
        "approval": "auto",
        "priority": 5,
        "depends_on": [],
        "origin": key,
        "inputs": [f"教训候选 {key}: {cand['symptom']} / {cand['root_cause']}",
                   f"修复口径: {cand.get('fix', '')}",
                   "失败现场: state/<project>/orders/*.agent.log 与 agent_runs.jsonl"
                   "（先读现场再写用例；若信息不足以复现症状，输出 SUMMARY: 说明缺什么，不要硬编用例）"],
        "constraints": ["只新增测试文件，不改业务代码", "用例必须能复现候选描述的症状"],
        "acceptance": ["新增用例在门禁中运行且通过", "用例断言覆盖候选的 fix 口径"],
        "evidence": [f"tests/static/test_lesson_{key.replace('-', '_')}.py"],
        "allowed_paths": ["tests/**"],
    }


def append_card(backlog_path: str, task: dict) -> None:
    """向 backlog 追加一张卡（文本追加保留注释）；重复 id 跳过。"""
    from agentops_hub import plan
    data = plan.load(backlog_path)
    if any(t["id"] == task["id"] for t in data["tasks"]):
        return
    import yaml
    block = yaml.safe_dump([task], allow_unicode=True, sort_keys=False,
                           default_flow_style=False)
    block = "\n".join("  " + line if line.strip() else line
                      for line in block.splitlines())
    with open(backlog_path, "a", encoding="utf-8") as fh:
        fh.write("\n" + block + "\n")
    plan.load(backlog_path)  # 追加后立即校验，坏卡当场暴露