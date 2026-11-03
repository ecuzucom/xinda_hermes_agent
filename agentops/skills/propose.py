"""技能晋升提案：只**产出**提案，绝不直接扩权。

为什么不让 Agent 自己写 team.yaml
    `doc/09 §11.2` 的技能沉淀门禁写着“评审 + 人工批准 + 测试全绿 + 证据”。如果
    Agent 能直接改 `team.yaml` / `openclaw_skill_tree.yaml` / `SKILL.md`，这套门禁
    就是一句注释：它只要给自己加一条 `mcp_tools: [...fire_module_hw]` 就完成了
    “扩权”。

    所以这里只把“我想把这个流程固化成技能”写成 proposal，落到
    `data/logs/team/skills/`，由 reviewer 与人工决定要不要写进真源。

边界
    * 不写 `config/agents/**`、不写 `config/openclaw_skill_tree.yaml`、不写 `SKILL.md`；
    * `mcp_tools` 只能是 10 个工具的**子集**，且永远不含喷放；
    * 提案必须带证据路径（存在性校验）与门禁输出。
"""
import argparse
import datetime
import os
import re
import sys

from agentops import paths
from agentops.checks.mcp_surface import MCP_TOOLS

ROLES = ("coordinator", "architect", "engineer", "reviewer", "documenter")
TARGETS = ("team", "skill_tree", "skill_md")
SKILL_ID = re.compile(r"^[a-z][a-z0-9_]{2,39}$")


def proposal_dir():
    return os.path.join(paths.TEAM_DIR, "skills")


def build(skill_id, owner, target, rationale, mcp_tools, evidence, gate="",
          diff="", preconditions=None, forbidden=None):
    """构造提案文本并做全部校验；返回 (path, markdown)。"""
    if not SKILL_ID.match(skill_id or ""):
        raise ValueError(f"skill_id 必须是小写下划线名（3-40 字符）: {skill_id!r}")
    if owner not in ROLES:
        raise ValueError(f"owner 必须是五角色之一: {owner!r}")
    if target not in TARGETS:
        raise ValueError(f"target 必须是 {TARGETS}: {target!r}")
    if not rationale or len(rationale) < 10:
        raise ValueError("rationale 太短：提案要写清“为什么值得固化成技能”")
    tools = list(mcp_tools or [])
    unknown = sorted(set(tools) - set(MCP_TOOLS))
    if unknown:
        raise ValueError(f"mcp_tools 只能是 10 个工具的子集，越权: {unknown}")
    if any("module" in tool for tool in tools):
        raise ValueError("喷放工具永远不在工具面内")
    if not evidence:
        raise ValueError("提案必须带证据路径（至少一条）")
    for item in evidence:
        if not os.path.exists(os.path.join(paths.WS, item)):
            raise ValueError(f"证据不存在: {item}")
    pre = list(preconditions or [])
    if not pre:
        raise ValueError("preconditions 不能为空：没有前置条件的技能等于无条件执行")

    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(proposal_dir(), f"{skill_id}_{stamp}.md")
    lines = [
        f"# 技能晋升提案：{skill_id}",
        "",
        f"- 目标真源: `{target}`（**未写入**，需 reviewer PASS + 人工批准）",
        f"- 归属角色: `{owner}`",
        f"- 工具面: {', '.join(f'`{t}`' for t in tools) or '（无）'}",
        f"- 生成时间: {stamp}",
        f"- 建议落点: config/agents/team.yaml 的 skills / "
        f"config/openclaw_skill_tree.yaml / src/insp_openclaw_skill/SKILL.md",
        "",
        "## 1. 为什么固化成技能",
        rationale.strip(),
        "",
        "## 2. 前置条件",
    ]
    lines += [f"- {item}" for item in pre]
    lines += ["", "## 3. 禁止项"]
    lines += [f"- {item}" for item in (forbidden or
                                       ["不扩大工具面", "不新增 ROS 通路",
                                        "不绕过安全桥", "不触发喷放"])]
    lines += ["", "## 4. 证据"]
    lines += [f"- `{item}`" for item in evidence]
    if gate:
        lines += ["", "## 5. 门禁输出", "```text", gate.strip(), "```"]
    if diff:
        lines += ["", "## 6. 真源草案（未应用）", "```diff", diff.strip(), "```"]
    lines += [
        "",
        "## 7. 晋升检查（缺一不可，抄自 doc/09 §11.2）",
        "- [ ] reviewer 确认：不扩大工具面 / 不绕过安全桥 / 不新增 ROS 通路",
        "- [ ] 人工批准（`Approved-by:` 写进合并提交）",
        "- [ ] 写入正确真源并同步文档",
        "- [ ] `make hermes-team` + `make test-static` 全绿",
        "- [ ] 至少一条可复现证据（命令 + 输出/报告路径）",
        "",
    ]
    markdown = "\n".join(lines)
    os.makedirs(proposal_dir(), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(markdown)
    os.replace(tmp, path)
    return path, markdown


def main(argv=None):
    parser = argparse.ArgumentParser(description="技能晋升提案（只写 data/logs）")
    parser.add_argument("--skill-id", required=True)
    parser.add_argument("--owner", required=True, choices=ROLES)
    parser.add_argument("--target", default="team", choices=TARGETS)
    parser.add_argument("--rationale", required=True)
    parser.add_argument("--mcp-tool", action="append", default=[])
    parser.add_argument("--evidence", action="append", default=[])
    parser.add_argument("--precondition", action="append", default=[])
    parser.add_argument("--gate", default="")
    parser.add_argument("--diff-file", default="")
    args = parser.parse_args(argv)
    diff = ""
    if args.diff_file:
        try:
            diff = paths.read_text(os.path.join(paths.WS, args.diff_file))
        except OSError as exc:
            print(f"SKILL_ERROR: 读不到 diff 文件: {exc}", file=sys.stderr)
            return 3
    try:
        path, _ = build(args.skill_id, args.owner, args.target, args.rationale,
                        args.mcp_tool, args.evidence, args.gate, diff,
                        args.precondition)
    except ValueError as exc:
        print(f"SKILL_REFUSED: {exc}", file=sys.stderr)
        return 2
    print(f"SKILL_PROPOSAL {paths.rel(path)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
