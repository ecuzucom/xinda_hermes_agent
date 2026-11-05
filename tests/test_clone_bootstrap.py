"""全新克隆的自举断言（教训 HC-09 / HC-10 与框架卡 FC-06 的钉住用例）。

为什么需要这个文件
    `HC-07` 的根因——「运行现场文件与版本控制里的 `*.example` 模板混在同一条加载路径上，
    加载器不做 example 回退」——在 `HC-09` 里又复发了三次（backlog / lessons / registry），
    在 `HC-10` 里以另一种形态复发一次（配置指错时中枢体检崩栈而不是打一行 FAIL）。
    散文里写「新克隆请先 cp」挡不住下一次重构，所以把这些口径钉成断言。

边界
    只用 tmp_path 与 monkeypatch，不依赖本机 `projects.yaml`，也不动运行现场文件。

分工（不要和 `tests/test_example_fallback.py` 互相抄）
    那个文件测「显式传路径」时的回退与两份都缺的提示；本文件测「不传路径时模块默认
    常量是否仍走回退」（`main()` 就是这条路径，`load(path=BACKLOG)` 式默认参数会冻结
    常量，正是当初漏掉的那类缺陷），外加 `plan --check` 的可执行提示、`legion_check`
    的 registry↔projects 对账与 FC-06 入库卡库。
"""
import importlib.util
import os
import re
import shutil

import pytest

WS = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _module(name, relpath):
    spec = importlib.util.spec_from_file_location(name, os.path.join(WS, relpath))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------- HC-09：example 回退

def test_backlog_loader_falls_back_to_template(tmp_path, monkeypatch, capsys):
    """backlog.yaml 是运行现场；缺失时用入库模板起步并显式告警，不许崩栈。"""
    from agentops.loop import plan
    shutil.copy(os.path.join(WS, "agentops/loop/backlog.example.yaml"),
                tmp_path / "backlog.example.yaml")
    monkeypatch.setattr(plan, "BACKLOG", str(tmp_path / "backlog.yaml"))
    data = plan.load()
    assert data["tasks"], "模板读出来是空的，回退等于没修"
    err = capsys.readouterr().err
    assert "BACKLOG_FALLBACK" in err and "backlog.example.yaml" in err


def test_lessons_loader_falls_back_to_template(tmp_path, monkeypatch, capsys):
    from agentops.memory import check
    shutil.copy(os.path.join(WS, "agentops/memory/lessons.example.yaml"),
                tmp_path / "lessons.example.yaml")
    monkeypatch.setattr(check, "LESSONS", str(tmp_path / "lessons.yaml"))
    data = check.load()
    assert len(data["lessons"]) == 5
    assert "LESSONS_FALLBACK" in capsys.readouterr().err


def test_registry_template_exists_and_falls_back(tmp_path, monkeypatch, capsys):
    """registry.yaml 原先连 `.example` 都没有（HC-09 第 2 条），本仓必须自带模板。"""
    from agentops import inventory
    template = os.path.join(WS, "agentops/registry.example.yaml")
    assert os.path.exists(template), "缺 agentops/registry.example.yaml"
    shutil.copy(template, tmp_path / "registry.example.yaml")
    monkeypatch.setattr(inventory, "REGISTRY", str(tmp_path / "registry.yaml"))
    data = inventory.load()
    assert data["agents"], "模板里没有 agent 条目"
    assert "REGISTRY_FALLBACK" in capsys.readouterr().err


def test_plan_main_reports_actionable_error_not_traceback(tmp_path, monkeypatch, capsys):
    """模板也缺时，`--check` 要打一行可执行提示，不许把 traceback 甩给使用者。"""
    from agentops.loop import plan
    monkeypatch.setattr(plan, "BACKLOG", str(tmp_path / "backlog.yaml"))
    rc = plan.main(["--check"])
    out = capsys.readouterr()
    assert rc == 3
    assert "BACKLOG_ERROR" in out.err
    assert "backlog.example.yaml" in out.err
    assert "Traceback" not in out.err + out.out


# ------------------------------------------------------ HC-10②：registry↔projects 对账

def _registry(ledger):
    return {"divisions": [{
        "id": "demo-zy", "repo": "<ws>/demo_zy", "stack": "java",
        "ledger": ledger, "gate": "true", "owner_profile": "engineer",
        "risk_policy": "auto", "source_of_truth": "<ws>/demo_zy/README.md"}]}


def _projects(backlog, enabled):
    # repo 写成仓内相对形态即可：cross_check 只比对 id 与 backlog/ledger。
    return {"projects": [{"id": "demo-zy", "repo": "demo_zy",
                          "policy": "policies/demo.yaml", "backlog": backlog,
                          "lessons": "projects/demo/lessons.yaml",
                          "gates": ["true"], "enabled": enabled}]}


def test_legion_cross_check_flags_drift_for_enabled_project(tmp_path):
    lc = _module("legion_check_x", "scripts/legion_check.py")
    ws = tmp_path
    (ws / "demo_zy").mkdir()
    (ws / "demo_zy" / "README.md").write_text("# demo\n", encoding="utf-8")
    drift, warns = lc.cross_check(
        _registry(f"<ws>/demo_zy/agentops/loop/backlog.yaml"),
        _projects(f"{ws}/demo_zy/docs/report.md", True), ws_root=str(ws))
    assert drift and "demo-zy" in drift[0], (drift, warns)
    assert warns == []


def test_legion_cross_check_only_warns_for_disabled_project(tmp_path):
    """观察位（enabled: false）不阻断门禁，但要出声——它正是「双真源」最容易长回来的地方。"""
    lc = _module("legion_check_y", "scripts/legion_check.py")
    ws = tmp_path
    (ws / "demo_zy").mkdir()
    (ws / "demo_zy" / "README.md").write_text("# demo\n", encoding="utf-8")
    drift, warns = lc.cross_check(
        _registry(f"<ws>/demo_zy/agentops/loop/backlog.yaml"),
        _projects(f"{ws}/demo_zy/docs/report.md", False), ws_root=str(ws))
    assert drift == [], drift
    assert warns and "demo-zy" in warns[0], warns


def test_legion_cross_check_accepts_matching_ledger(tmp_path):
    lc = _module("legion_check_z", "scripts/legion_check.py")
    ws = tmp_path
    (ws / "demo_zy").mkdir()
    (ws / "demo_zy" / "README.md").write_text("# demo\n", encoding="utf-8")
    ledger = f"<ws>/demo_zy/agentops/loop/backlog.yaml"
    drift, warns = lc.cross_check(
        _registry(ledger), _projects(f"{ws}/demo_zy/agentops/loop/backlog.yaml", True),
        ws_root=str(ws))
    assert (drift, warns) == ([], []), (drift, warns)


# ------------------------------------------------------------------ FC-06：入库卡库

def test_legion_backlog_is_machine_truth():
    """框架自身的跨项目卡必须能被 `plan --check` 校验（此前只住在 docs 的围栏块里）。"""
    from agentops.loop import plan
    path = os.path.join(WS, "agentops/loop/legion-backlog.yaml")
    assert os.path.exists(path), "缺框架卡库 agentops/loop/legion-backlog.yaml"
    data = plan.load(path)
    ids = {t["id"] for t in data["tasks"]}
    assert {"FC-01", "FC-02", "FC-03", "FC-04", "FC-05", "FC-06"} <= ids, sorted(ids)
    assert plan.validate(data) is True


def test_legion_backlog_is_not_ignored():
    """它必须能入库：被 .gitignore 命中就等于把 HC-09 的坑原地复制一遍。"""
    path = "agentops/loop/legion-backlog.yaml"
    if not shutil.which("git"):
        pytest.skip("无 git 可执行")
    import subprocess
    out = subprocess.run(["git", "-C", WS, "check-ignore", "-q", path],
                         capture_output=True, text=True)
    assert out.returncode != 0, f"{path} 被 .gitignore 命中，无法成为入库真源"


_LEDGER_ROW = re.compile(
    r"^- id: (?P<id>\S+) · (?P<status>[^\s·]+) · (?P<risk>[^\s·]+) · "
    r"(?P<owner>[^\s·]+) ——",
    re.M,
)


def _ledger_rows(doc):
    """把 `docs/04` 的卡行解析成 {卡号: (status, risk_level, owner)}。"""
    return {
        m.group("id"): (m.group("status"), m.group("risk"), m.group("owner"))
        for m in _LEDGER_ROW.finditer(doc)
    }


def _mirror_mismatches(tasks, doc):
    """真源 vs 人读镜像的字段级对账，返回可读的失配列表（空列表 == 一致）。

    本函数只比 `docs/04` 人读视图**实际携带**的三个字段。`priority` 不在镜像里，
    所以它不受本门保护 —— 这是如实的边界，不是漏了：要护它得先给镜像加一列。
    """
    rows = _ledger_rows(doc)
    bad = []
    for t in tasks:
        tid = t["id"]
        if f"id: {tid}" not in doc:
            bad.append(f"{tid}: 台账视图缺少这张卡")
            continue
        if tid not in rows:
            bad.append(f"{tid}: 镜像行的字段列不合格式（应为 `- id: X · status · risk · owner ——`）")
            continue
        want = (str(t["status"]), str(t["risk_level"]), str(t["owner"]))
        if rows[tid] != want:
            bad.append(f"{tid}: 镜像={rows[tid]} 真源={want}")
    for tid in sorted(set(rows) - {t["id"] for t in tasks}):
        bad.append(f"{tid}: 镜像里有、卡库里没有（反向漂移）")
    return bad


def test_ledger_doc_mirrors_every_card_in_machine_truth():
    """人读镜像必须逐卡逐字段等于机器真源，只比卡号挡不住「两份各改一半」。

    FC-21 / 教训 HC-22：断言曾只有一句 `f"id: {t['id']}" not in doc`，于是把卡的
    status 从 planned 改回 backlog 而不动镜像，all_gate.sh 照样全绿。
    """
    from agentops.loop import plan
    data = plan.load(os.path.join(WS, "agentops/loop/legion-backlog.yaml"))
    doc = open(os.path.join(WS, "docs/04_军团台账.md"), encoding="utf-8").read()
    bad = _mirror_mismatches(data["tasks"], doc)
    assert bad == [], "台账镜像与机器真源失配:\n  " + "\n  ".join(bad)


def test_ledger_mirror_assertion_is_not_hollowed_out():
    """自检：断言必须真的会判红——改坏一个字段就得不一致，否则它又是空炮。"""
    tasks = [{"id": "FC-99", "status": "planned", "risk_level": "auto", "owner": "engineer"}]
    good = "- id: FC-99 · planned · auto · engineer —— 示例\n"
    assert _mirror_mismatches(tasks, good) == []
    drifted = "- id: FC-99 · backlog · auto · engineer —— 示例\n"
    assert any("FC-99" in m for m in _mirror_mismatches(tasks, drifted)), "status 漂移没被判出"
    risk_drifted = "- id: FC-99 · planned · human · engineer —— 示例\n"
    assert any("FC-99" in m for m in _mirror_mismatches(tasks, risk_drifted)), "risk 漂移没被判出"
    owner_drifted = "- id: FC-99 · planned · auto · documenter —— 示例\n"
    assert any("FC-99" in m for m in _mirror_mismatches(tasks, owner_drifted)), "owner 漂移没被判出"
    assert any("FC-99" in m for m in _mirror_mismatches(tasks, "")), "缺卡没被判出"
    ghost = "- id: FC-98 · planned · auto · engineer —— 幽灵\n"
    assert any("FC-98" in m for m in _mirror_mismatches(tasks, ghost)), "反向漂移没被判出"
    sloppy = "- id: FC-99 | planned | auto | engineer\n"
    assert any("不合格式" in m for m in _mirror_mismatches(tasks, sloppy)), "坏行式没被判出"
