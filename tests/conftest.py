"""测试夹具：隔离 hub（schemas/policies/evals 拷贝）+ 临时项目 git 仓库。

所有测试不依赖 GPU / ROS / 网络 / 真实项目仓库。
"""
import os
import shutil
import subprocess

import pytest

from agentops_hub import util

REAL_HUB = util.HUB


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True,
                   capture_output=True, text=True)


@pytest.fixture
def hub_env(tmp_path, monkeypatch):
    hub = tmp_path / "hub"
    hub.mkdir()
    for d in ("schemas", "policies", "evals"):
        shutil.copytree(os.path.join(REAL_HUB, d), hub / d)
    monkeypatch.setattr(util, "HUB", str(hub))
    monkeypatch.setattr(util, "STATE", str(tmp_path / "state"))
    return hub


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "test@agentops.local")
    git(r, "config", "user.name", "agentops-test")
    (r / "README.md").write_text("# demo\n", encoding="utf-8")
    (r / "doc").mkdir()
    (r / "doc" / "index.md").write_text("# doc\n", encoding="utf-8")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "baseline")
    return r


@pytest.fixture
def proj(hub_env, repo):
    from agentops_hub.config import Project
    card = {
        "id": "T-DEMO",
        "objective": "演示卡：新增一篇文档验证闭环",
        "status": "backlog",
        "risk_level": "auto",
        "owner": "test",
        "approval": "auto",
        "priority": 5,
        "depends_on": [],
        "inputs": ["fixture"],
        "constraints": ["只改 doc"],
        "acceptance": ["doc/note.md 存在"],
        "evidence": ["doc/note.md"],
        "allowed_paths": ["doc/**"],
        "script": [{"op": "write", "path": "doc/note.md",
                    "content": "# note\n"}],
    }
    backlog = hub_env / "projects" / "demo" / "backlog.yaml"
    backlog.parent.mkdir(parents=True, exist_ok=True)
    util.dump_yaml(str(backlog), {"version": "1.0", "project": "demo",
                                  "tasks": [card]})
    lessons_file = hub_env / "projects" / "demo" / "lessons.yaml"
    util.dump_yaml(str(lessons_file), {"version": "1.0", "lessons": []})
    return Project(
        id="demo", repo=str(repo), policy="policies/demo.yaml",
        backlog="projects/demo/backlog.yaml",
        lessons="projects/demo/lessons.yaml",
        gates=["true"], reload=[], health=[], snapshots=[], telemetry=[])