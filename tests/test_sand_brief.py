"""`scripts/sand_brief.py`：卡 → 施工单的投影必须无损（2026-12-07）。

钉住三件事：
1. 卡上的 objective / allowed_paths / acceptance 必须**原样**出现在施工单里——
   漏一条，执行端就会在无人察觉的地方越界或提前收工；
2. 找不到卡要非零退出，不能打印半张空单子当成功；
3. 两种方言（v1 `scope:` / v2 `project:`）都要能读——卡库格式不该决定能不能派单。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import yaml

WS = Path(__file__).resolve().parents[1]
SCRIPT = str(WS / "scripts" / "sand_brief.py")

V2 = {
    "version": "1.0",
    "updated": "2026-12-07",
    "project": "demo",
    "tasks": [{
        "id": "T-DEMO-001",
        "objective": "把 README 的快速开始缩到三步以内",
        "status": "backlog",
        "risk_level": "confirm",
        "owner": "engineer",
        "approval": "none",
        "priority": 5,
        "depends_on": [],
        "inputs": ["README.md"],
        "constraints": ["不删既有章节", "不改门禁脚本"],
        "acceptance": ["bash scripts/all_gate.sh 输出 ALL_GATE_OK",
                       "README 的快速开始不超过三步"],
        "evidence": ["agentops/runs/T-DEMO-001/"],
        "allowed_paths": ["README.md", "docs/"],
    }],
}


def _run(*args, cwd=None):
    return subprocess.run([sys.executable, SCRIPT, *args],
                          capture_output=True, text=True, cwd=cwd)


def test_brief_carries_card_fields_verbatim(tmp_path):
    backlog = tmp_path / "backlog.yaml"
    backlog.write_text(yaml.safe_dump(V2, allow_unicode=True), encoding="utf-8")
    out = _run("--backlog", str(backlog), "--card", "T-DEMO-001")
    assert out.returncode == 0, out.stderr
    card = V2["tasks"][0]
    assert card["objective"] in out.stdout
    for path in card["allowed_paths"]:
        assert path in out.stdout, f"施工单漏了可写路径 {path}"
    for crit in card["acceptance"]:
        assert crit in out.stdout, f"施工单漏了判据 {crit}"
    assert "回报格式" in out.stdout
    assert "以卡为准" in out.stdout


def test_missing_card_exits_nonzero(tmp_path):
    backlog = tmp_path / "backlog.yaml"
    backlog.write_text(yaml.safe_dump(V2, allow_unicode=True), encoding="utf-8")
    out = _run("--backlog", str(backlog), "--card", "T-NOPE-999")
    assert out.returncode == 3
    assert out.stdout.strip() == "", "找不到卡却打印了半张单子"


def test_v1_dialect_is_readable(tmp_path):
    v1 = {"version": "1.0", "scope": "agent-self-iteration", "tasks": [
        {"id": "AG-09", "objective": "把某个 loader 的回退路径写进文档",
         "status": "backlog", "risk_level": "human", "owner": "engineer",
         "approval": "none", "priority": 60, "depends_on": [],
         "inputs": ["agentops/guard/"], "constraints": ["只改文档"],
         "acceptance": ["docs 里出现该 loader 的回退说明"],
         "evidence": ["docs/"], "allowed_paths": ["docs/"]}]}
    backlog = tmp_path / "backlog.yaml"
    backlog.write_text(yaml.safe_dump(v1, allow_unicode=True), encoding="utf-8")
    out = _run("--backlog", str(backlog), "--card", "AG-09")
    assert out.returncode == 0, out.stderr
    assert "只出报告与分析" in out.stdout, "human 级没有渲染成只读口径"


def test_missing_backlog_exits_2(tmp_path):
    out = _run("--backlog", str(tmp_path / "nope.yaml"), "--list")
    assert out.returncode == 2