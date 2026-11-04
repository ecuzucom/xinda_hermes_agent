"""项目适配层：projects.yaml 是唯一真源，回答"迭代谁、怎么验、怎么重载"。

边界
    * 只登记已经存在的项目；repo 必须是独立 git 仓库（worktree 隔离的前提）；
    * gates / reload / health 全是命令列表，hub 不猜测项目构建方式；
    * 未登记的项目一律拒绝迭代（fail-fast，防止把整个 /tools 大仓卷进来）。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from agentops_hub import util


@dataclass
class Project:
    id: str
    repo: str
    policy: str                      # guard 分级策略（hub 内相对路径）
    backlog: str                     # 任务卡真源（hub 内相对路径）
    lessons: str                     # 教训库（hub 内相对路径）
    gates: list = field(default_factory=list)        # 提交前必须全绿的命令
    reload: list = field(default_factory=list)       # 合并后热重载命令
    health: list = field(default_factory=list)       # 重载后健康检查命令
    snapshots: list = field(default_factory=list)    # 重载前备份的配置文件绝对路径
    telemetry: list = field(default_factory=list)    # 采集源（jsonl/log 绝对路径）
    agent_cmd: list = field(default_factory=list)    # 无头执行器命令模板，{prompt} 占位
    complex_agent_cmd: list = field(default_factory=list)  # 卡上 lane: complex 的外派命令（Qoder-CN CLI）
    gate_timeout: int = 900
    agent_timeout: int = 1800        # complex/云档与本地卡未配 local_agent_timeout 时的上限
    local_agent_timeout: int = 600   # 本地档单独短超时（快重排卡死的本地卡，不占队头）
    enabled: bool = True

    def path(self, rel: str) -> str:
        return util.p(rel)


def load_projects(path: str | None = None) -> dict[str, Project]:
    path = path or util.p("projects.yaml")
    data = util.load_yaml(path)
    util.validate(data, util.load_schema("projects.json"), "projects")
    out = {}
    for item in data["projects"]:
        proj = Project(**item)
        if proj.id in out:
            raise ValueError(f"项目 id 重复: {proj.id}")
        out[proj.id] = proj
    return out


def get_project(pid: str, path: str | None = None) -> Project:
    projects = load_projects(path)
    if pid not in projects:
        raise KeyError(f"项目未登记: {pid}（可选: {sorted(projects)}）")
    proj = projects[pid]
    if not proj.enabled:
        raise ValueError(f"项目已停用: {pid}")
    return proj


def assert_repo(proj: Project) -> None:
    """repo 必须是独立 git 仓库根；嵌在别人的大仓里会让 worktree/回滚殃及池鱼。"""
    if not os.path.isdir(proj.repo):
        raise RuntimeError(f"repo 不存在: {proj.repo}")
    top = util.git(proj.repo, "rev-parse", "--show-toplevel").strip()
    if os.path.realpath(top) != os.path.realpath(proj.repo):
        raise RuntimeError(
            f"{proj.id}: {proj.repo} 不是独立 git 仓库根（实际根 {top}）。"
            f"先运行 bin/init-project-repo {proj.id}")


def state_dir(pid: str, *parts: str) -> str:
    d = os.path.join(util.STATE, pid, *parts)
    os.makedirs(d, exist_ok=True)
    return d