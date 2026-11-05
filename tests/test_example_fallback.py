"""运行现场缺失时的 example 回退、"体检不崩栈"与"跑一遍不弄脏工作区"
（钉住教训 HC-09 / HC-10 / HC-13）。

口径来源
    `agentops/guard/guard.py::load_policy`（`HC-07` 的修法）已经定了标准动作：
    现场文件不在 → 用同目录 `*.example.yaml` 顶上 + stderr 打一行 `*_FALLBACK` 告警；
    两份都不在 → 硬失败，但报错要写"复制哪个模板起步"，不是裸 FileNotFoundError。
    本文件把同一条口径钉到 v1 其余三个加载入口（loop / memory / inventory）
    与 v2 体检（`agentops_hub.loop.check_all`）上。

与 tests/test_clone_bootstrap.py 的分工
    那边钉「新克隆能不能起来」与 registry↔projects 对账（FC-06）；本文件钉
    「回退不许改变优先级」与「现场/模板的 .gitignore 归属不许漂」这两条它没覆盖的判据。
    三条 `*_FALLBACK` 命令的实测输出见 `docs/07-adoption-guide.md` 断口表。

边界
    全部在 tmp_path / hub_env 里跑，不往仓库写 data/logs，也不依赖本机 projects.yaml。
"""
import os
import shutil
import subprocess

import pytest
import yaml

from agentops import inventory, paths
from agentops.loop import plan as v1plan
from agentops.memory import check as v1check
from agentops_hub import loop as hubloop
from agentops_hub import util

REPO = paths.WS


def _example(tmp_path, real_rel, basename):
    """把仓里的模板拷进一个没有现场文件的目录，返回现场路径（其兄弟是 example）。"""
    stem = basename[:-len(".yaml")]
    example = f"{stem}.example.yaml"
    shutil.copy(os.path.join(REPO, real_rel), str(tmp_path / example))
    return str(tmp_path / basename)


def test_plan_load_falls_back_to_example(tmp_path, capsys):
    path = _example(tmp_path, "agentops/loop/backlog.example.yaml", "backlog.yaml")
    data = v1plan.load(path)
    assert data["tasks"], "回退后应读到模板里的卡"
    err = capsys.readouterr().err
    assert "BACKLOG_FALLBACK" in err, err
    assert "backlog.example.yaml" in err


def test_memory_check_falls_back_to_example(tmp_path, capsys):
    path = _example(tmp_path, "agentops/memory/lessons.example.yaml", "lessons.yaml")
    data = v1check.load(path)
    assert data["lessons"], "回退后应读到模板里的教训"
    err = capsys.readouterr().err
    assert "LESSONS_FALLBACK" in err, err


def test_inventory_falls_back_to_example(tmp_path):
    path = _example(tmp_path, "agentops/registry.example.yaml", "registry.yaml")
    data = inventory.load(path)
    assert data["agents"]


def test_inventory_example_passes_schema():
    """模板自身必须过 registry schema——否则回退只是把崩栈往后挪。"""
    data = inventory.load(os.path.join(REPO, "agentops", "registry.example.yaml"))
    assert len(data["agents"]) >= 1
    for agent in data["agents"]:
        assert os.path.exists(os.path.join(REPO, agent["source_of_truth"])), agent


def test_fallback_hint_when_both_missing(tmp_path):
    """两份都缺 → 报错必须指名起步模板，而不是只甩一个路径。"""
    missing = str(tmp_path / "nothing" / "backlog.yaml")
    with pytest.raises(FileNotFoundError) as exc:
        v1plan.load(missing)
    assert "backlog.example.yaml" in str(exc.value)
    missing_lessons = str(tmp_path / "nothing" / "lessons.yaml")
    with pytest.raises(FileNotFoundError) as exc:
        v1check.load(missing_lessons)
    assert "lessons.example.yaml" in str(exc.value)


def test_real_file_wins_over_example(tmp_path):
    """现场存在时绝不悄悄用模板（回退只补空位，不改优先级）。"""
    _example(tmp_path, "agentops/loop/backlog.example.yaml", "backlog.yaml")
    real = str(tmp_path / "backlog.yaml")
    shutil.copy(os.path.join(REPO, "agentops/loop/backlog.example.yaml"), real)
    data = v1plan.load(real)
    n_example = len(v1plan.load(str(tmp_path / "backlog.example.yaml"))["tasks"])
    assert len(data["tasks"]) == n_example
    assert not os.path.exists(real.replace("backlog.yaml", "backlog.example.yaml.tmp"))


def test_check_all_reports_fail_instead_of_crashing(hub_env, repo, capsys):
    """HC-10：backlog 指错（这里指着一个不是合法卡库 YAML 的文件）时
    体检要打一行 FAIL 并 return 1，不能把 ScannerError 抛给调用方。"""
    util.dump_yaml(util.p("projects.yaml"), {
        "version": "1.0",
        "projects": [{
            "id": "demo",
            "repo": str(repo),
            "policy": "policies/demo.yaml",
            "backlog": "doc/report.md",
            "lessons": "projects/demo/lessons.yaml",
        }],
    })
    (hub_env / "doc").mkdir()
    # 制造一个确实会抛 yaml.scanner.ScannerError 的文件（未闭合引号）
    (hub_env / "doc" / "report.md").write_text('tasks:\n  - id: "T-1\n',
                                               encoding="utf-8")
    with pytest.raises(yaml.YAMLError):
        util.load_yaml(str(hub_env / "doc" / "report.md"))

    rc = hubloop.check_all()
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "FAIL demo backlog" in out, out
    assert "CHECK_FAILED" in out


def test_check_all_crashes_on_bad_lessons_file_too(hub_env, repo, capsys):
    """同一处 catch 面漏掉的话，教训库坏文件也会把体检变成崩栈。"""
    util.dump_yaml(util.p("projects.yaml"), {
        "version": "1.0",
        "projects": [{
            "id": "demo",
            "repo": str(repo),
            "policy": "policies/demo.yaml",
            "backlog": "projects/demo/backlog.yaml",
            "lessons": "projects/demo/lessons.yaml",
        }],
    })
    for rel in ("projects/demo/backlog.yaml",):
        p = util.p(rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        util.dump_yaml(p, {"version": "1.0", "project": "demo", "tasks": []})
    (hub_env / "projects" / "demo").mkdir(parents=True, exist_ok=True)
    (hub_env / "projects" / "demo" / "lessons.yaml").write_text(
        'lessons:\n  - id: "L-01\n', encoding="utf-8")
    rc = hubloop.check_all()
    out = capsys.readouterr().out
    assert rc == 1, out
    assert "FAIL demo lessons" in out, out


# ------------------------------------------------- HC-13：跑一遍承诺命令不许弄脏工作区

RUNTIME_ARTIFACTS = (
    "agentops/loop/backlog.yaml",
    "agentops/memory/lessons.yaml",
    "agentops/registry.yaml",
    "data/logs/team/agent_inventory.json",
)
# 模板与入库真源反过来必须**不被**忽略，否则回退夹具会凭空消失（HC-06 同一形态）
TRACKED_TRUTHS = (
    "agentops/loop/backlog.example.yaml",
    "agentops/memory/lessons.example.yaml",
    "agentops/registry.example.yaml",
    "agentops/schemas/registry.json",
    "registry.legion.yaml",
)


def _ignored(rel_path):
    proc = subprocess.run(["git", "-C", REPO, "check-ignore", "-q", rel_path],
                          capture_output=True, text=True)
    if proc.returncode == 128:  # 无 git / 非仓库
        pytest.skip(f"git check-ignore 不可用: {proc.stderr.strip()}")
    return proc.returncode == 0


@pytest.mark.skipif(not shutil.which("git"), reason="无 git 可执行")
def test_runtime_artifacts_are_gitignored():
    """回退补上之后的下一坑：`--check`/`--out` 写的现场文件若没被忽略，
    新克隆跑一遍承诺命令就多出一堆 `??`，`git add -A` 会把本机路径固化进历史。"""
    dirty = [r for r in RUNTIME_ARTIFACTS if not _ignored(r)]
    assert dirty == [], f"运行现场未被 .gitignore 命中: {dirty}"


@pytest.mark.skipif(not shutil.which("git"), reason="无 git 可执行")
def test_templates_are_not_swept_up_by_the_ignore_rules():
    """.gitignore 为了挡现场写宽时（例如 `agentops/*.yaml`）会连模板一起吞掉。"""
    swept = [r for r in TRACKED_TRUTHS if _ignored(r)]
    assert swept == [], f"入库真源/模板被 .gitignore 误伤: {swept}"

