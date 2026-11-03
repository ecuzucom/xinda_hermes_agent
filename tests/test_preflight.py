"""军团预检（tick 预演固化）：registry 驱动的逐战线 plan 校验。"""
import sys

import yaml

sys.path.insert(0, "scripts")
import legion_preflight  # noqa: E402


def _ledger(tmp_path, tid, broken=False):
    task = {"id": tid, "objective": f"目标 {tid} 描述足够长", "status": "backlog",
            "risk_level": "auto" if not broken else "none",
            "owner": "engineer", "approval": "auto", "priority": 5,
            "depends_on": [], "inputs": ["i"], "constraints": ["c"],
            "acceptance": ["a"], "evidence": ["e"], "allowed_paths": ["doc/"]}
    data = {"version": "1.0", "scope": "demo", "tasks": [task]}
    path = tmp_path / f"backlog_{tid}.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return str(path)


def _registry(tmp_path, entries):
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(
        {"divisions": entries}, allow_unicode=True), encoding="utf-8")
    return str(path)


def test_green_when_all_ledgers_valid(tmp_path):
    reg = _registry(tmp_path, [
        {"id": "d1", "ledger": _ledger(tmp_path, "AG-01")},
        {"id": "d2", "ledger": _ledger(tmp_path, "YY-02")}])
    assert legion_preflight.main([reg]) == 0


def test_red_on_contract_violation(tmp_path):
    reg = _registry(tmp_path, [
        {"id": "d1", "ledger": _ledger(tmp_path, "AG-01")},
        {"id": "d2", "ledger": _ledger(tmp_path, "YY-02", broken=True)}])
    assert legion_preflight.main([reg]) == 2


def test_red_on_missing_ledger(tmp_path):
    reg = _registry(tmp_path, [{"id": "d1", "ledger": str(tmp_path / "nope.yaml")}])
    assert legion_preflight.main([reg]) == 2


def test_ws_placeholder_expansion(tmp_path, monkeypatch):
    monkeypatch.setenv("WS_ROOT", str(tmp_path))
    ledger = _ledger(tmp_path, "XD-01")
    reg = _registry(tmp_path, [{"id": "d1", "ledger": "<ws>/backlog_XD-01.yaml"}])
    assert legion_preflight.main([reg]) == 0
