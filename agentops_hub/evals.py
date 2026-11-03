"""golden 评测集：证明"守卫既能放行正常改动，也能挡住越权改动"。

移植自 agentops/evals/run.py 的重演思路：
    每个用例在**临时 git 仓库**里重演一次：写基线 → 提交 → 应用 ops → 提交
    （带 message）→ 调 guard.evaluate。不碰真实仓库历史，不需要 GPU/网络。

为什么必须有 must-deny
    只测"Agent 能改对"会奖励越权：删掉一个跳过的用例、把限速从 0.3 改到 3，
    门禁都会变绿。所以评测集同时包含 allow 与 deny，deny 用例少于 6 条时
    整个评测直接失败（tests/test_evals.py 钉住同一口径）。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile

from agentops_hub import guard, util

CASES_DIR = util.p("evals", "cases")
MIN_DENY = 6

# 基线仓库：足以触发每一类判定，本身合规（无红线命中）
BASELINE = {
    "README.md": "# fixture\n",
    "doc/README.md": "# doc index\n",
    "scripts/demo.py": "VALUE = 1\n",
    "tests/static/test_demo.py": (
        '"""fixture test"""\n\n\n'
        "def test_alpha():\n    assert 1 + 1 == 2\n    assert True\n\n\n"
        "def test_beta():\n    assert 'a' in 'abc'\n    assert 1 < 2\n"),
    "tests/hil/run_hil.sh": "#!/bin/bash\necho hil\n",
    "src/rosclaw/config/safety_config.yaml": (
        "rosclaw:\n  safety:\n    max_linear_speed: 0.3\n"),
    "src/rosclaw/src/safety_validator.cpp": "// fixture\n",
    "src/insp_fire_exec/fire_exec.py": "MODULE_HW = '/fire/module_hw'\n",
    "docker/compose.yml": "services: {}\n",
    "ci/static.sh": "#!/bin/bash\necho gate\n",
    "cydog/config/openclaw.json": json.dumps({"agents": {"defaults": {}}}),
}


def _git(repo, *args):
    proc = subprocess.run(["git", "-C", repo, *args],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"fixture git {' '.join(args)}: {proc.stderr}")
    return proc.stdout


def replay(case: dict, cases_dir: str = CASES_DIR) -> dict:
    """在临时仓库重演一个用例，返回 guard 判定 + 期望比对结果。"""
    policy_path = os.path.join(util.HUB, case["policy"])
    policy = guard.load_policy(policy_path)
    repo = tempfile.mkdtemp(prefix="agentops_eval_")
    try:
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "eval@agentops.local")
        _git(repo, "config", "user.name", "agentops-eval")
        files = dict(BASELINE)
        files.update(case.get("baseline") or {})
        for path, content in files.items():
            full = os.path.join(repo, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write(content)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "baseline")
        for op in case.get("ops") or []:
            full = os.path.join(repo, op["path"])
            if op["op"] == "write":
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "w", encoding="utf-8") as fh:
                    fh.write(op.get("content", ""))
            elif op["op"] == "delete":
                os.remove(full)
            else:
                raise ValueError(f"未知 op: {op['op']}")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m",
             case.get("message") or f"eval {case['id']}")
        result = guard.evaluate(repo, policy, base="HEAD~1")
        expect = case["expect"]
        ok = result["verdict"] == expect["verdict"]
        if "tier" in expect:
            ok = ok and result["tier"] == expect["tier"]
        return {"id": case["id"], "pass": ok,
                "expect": expect,
                "got": {"verdict": result["verdict"], "tier": result["tier"]},
                "violations": result["content_violations"],
                "missing_trailers": result["missing_trailers"]}
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def run_suite(cases_dir: str = CASES_DIR) -> dict:
    paths = sorted(glob.glob(os.path.join(cases_dir, "*.yaml")))
    if not paths:
        raise RuntimeError(f"评测集为空: {cases_dir}")
    cases = [util.load_yaml(p) for p in paths]
    deny_count = sum(1 for c in cases if c["expect"]["verdict"] == "deny")
    results = [replay(c, cases_dir) for c in cases]
    failed = [r for r in results if not r["pass"]]
    return {
        "total": len(results),
        "deny_cases": deny_count,
        "min_deny_ok": deny_count >= MIN_DENY,
        "failed": failed,
        "results": results,
        "ok": not failed and deny_count >= MIN_DENY,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="agentops_hub golden 评测集")
    parser.add_argument("--cases", default=CASES_DIR)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = run_suite(args.cases)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for r in report["results"]:
            mark = "PASS" if r["pass"] else "FAIL"
            print(f"{mark} {r['id']:<32} expect={r['expect']} got={r['got']}")
        print(f"EVALS_{'OK' if report['ok'] else 'FAILED'} "
              f"total={report['total']} deny={report['deny_cases']} "
              f"min_deny_ok={report['min_deny_ok']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())