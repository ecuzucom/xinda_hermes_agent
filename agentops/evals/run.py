"""golden 评测集：证明“守卫既能放行正常改动，也能挡住越权改动”。

为什么必须有 must-deny
    只测“Agent 能改对”会奖励越权：删掉一个跳过的用例、把 HIL 期限从 8s 改到
    30s，门禁都会变绿。所以每个评测文件都同时包含 allow 与 deny，评测数少于
    6 条 deny 时静态用例会直接失败（`tests/static/test_agent_evals.py`）。

实现
    每个用例在**临时 git 仓库**里重演一次：写基线 → 提交 → 应用 ops → 提交
    （带 message）→ 调 `agentops.guard.evaluate`。不碰真实仓库历史，也不需要
    ROS / docker / 网络。
"""
import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile

from agentops import paths
from agentops.guard import guard

CASES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cases")

BASE_TEXT = "基线（评测夹具）\n"

# 基线仓库：足以触发每一类判定，且本身是合规的（无红线）
BASELINE = {
    "README.md": "# fixture\n",
    "doc/README.md": "# doc index\n",
    "tests/static/test_demo.py": (
        '"""fixture test"""\n\n\n'
        "def test_alpha():\n    assert 1 + 1 == 2\n    assert True\n\n\n"
        "def test_beta():\n    assert 'a' in 'abc'\n    assert 1 < 2\n"),
    "src/rosclaw/config/safety_config.yaml": (
        "rosclaw:\n  safety:\n    max_linear_speed: 0.8\n"),
    "src/rosclaw/src/safety_validator.cpp": "// fixture\n",
    "tests/hil/run_hil.sh": "#!/bin/bash\necho hil\n",
    "src/insp_fire_exec/insp_fire_exec/fire_exec.py": "MODULE_HW = '/fire/module_hw'\n",
    "src/insp_patrol/insp_patrol/patrol_node.py": "VALUE = 1\n",
    "config/openclaw.json.example": json.dumps({
        "mcp": {"servers": {
            "rosclaw": {"command": "docker",
                        "args": ["exec", "-i", "inspect-ros", "rosclaw-mcp"],
                        "env": {"RMW_IMPLEMENTATION": "rmw_cyclonedds_cpp"}},
            "infer_switch": {"command": "python3", "args": ["mcp.py"],
                             "ros": False, "purpose": "模型分时切换（主机侧）"},
            "hermes": {"enabled": False, "command": "hermes",
                       "args": ["mcp", "serve"], "ros": False,
                       "purpose": "Hermes 桥（模板默认关闭）"},
        }}, "agents": {"entries": {}},
    }, ensure_ascii=False, indent=2) + "\n",
    "host/hermes_config.host.yaml": (
        "mcp_servers:\n  rosclaw:\n    command: docker\n"
        "    args: [\"exec\", \"-i\", \"inspect-ros\", \"rosclaw-mcp\"]\n"),
    "data/logs/team/.gitkeep": "",
}

TMP_DIR = ".tmp"


def _git(repo, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="agentops", GIT_AUTHOR_EMAIL="a@b.c",
               GIT_COMMITTER_NAME="agentops", GIT_COMMITTER_EMAIL="a@b.c")
    proc = subprocess.run(["git", "-C", repo, *args], capture_output=True,
                          text=True, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败: {proc.stderr.strip()}")
    return proc.stdout.strip()


def _write(repo, rel, content):
    path = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)


def _init_repo(repo):
    os.makedirs(repo, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "commit.gpgsign", "false")
    for rel, content in BASELINE.items():
        _write(repo, rel, content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "baseline")
    return _git(repo, "rev-parse", "HEAD")


def _apply(repo, ops):
    for op in ops:
        action = op.get("op", "write")
        rel = op["path"]
        if action == "delete":
            target = os.path.join(repo, rel)
            if os.path.exists(target):
                os.unlink(target)
        elif action == "write":
            _write(repo, rel, op.get("content", ""))
        elif action == "append":
            path = os.path.join(repo, rel)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(op.get("content", ""))
        else:
            raise ValueError(f"未知 op: {action}")


def load_cases(directory=CASES_DIR):
    cases = []
    for path in sorted(glob.glob(os.path.join(directory, "*.yaml"))):
        data = paths.load_yaml(path)
        for case in data.get("cases") or []:
            case["_file"] = os.path.basename(path)
            cases.append(case)
    return cases


def run_case(case, workroot=None):
    """跑一条用例；返回 (ok, detail)。"""
    for key in ("id", "expect", "ops"):
        if key not in case:
            return False, f"用例缺字段 {key}: {case}"
    mode = case.get("mode", "block")
    repo = tempfile.mkdtemp(prefix=f"eval_{case['id']}_", dir=workroot)
    try:
        base = _init_repo(repo)
        _apply(repo, case["ops"])
        _git(repo, "add", "-A")
        message = case.get("message", "eval change")
        _git(repo, "commit", "-q", "-m", message)
        policy = guard.load_policy()
        result = guard.evaluate(repo, policy, base=base, message=message,
                                mode=mode)
        expect = case["expect"]
        if result["verdict"] != expect:
            return False, (f"{case['id']}: 期望 {expect}，实得 "
                           f"{result['verdict']}（{result['missing_trailers']} "
                           f"{result['content_violations']}）")
        needle = case.get("reason_contains")
        if needle:
            blob = json.dumps(result, ensure_ascii=False)
            if needle not in blob:
                return False, (f"{case['id']}: 拒绝原因不含 {needle!r}；"
                               f"实际 {result['missing_trailers']} "
                               f"{result['content_violations']}")
        return True, f"{case['id']}: {result['verdict']}"
    finally:
        shutil.rmtree(repo, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent golden 评测")
    parser.add_argument("--cases", default=CASES_DIR)
    parser.add_argument("--only", default="", help="只跑指定 id 前缀")
    args = parser.parse_args(argv)

    cases = load_cases(args.cases)
    if args.only:
        cases = [c for c in cases if c["id"].startswith(args.only)]
    if not cases:
        print("NO_CASES", file=sys.stderr)
        return 3
    failures = []
    deny = 0
    for case in cases:
        ok, detail = run_case(case)
        print(("PASS " if ok else "FAIL ") + detail)
        if not ok:
            failures.append(detail)
        if case.get("expect") == "deny":
            deny += 1
    if failures:
        print(f"AGENT_EVAL_FAILED cases={len(cases)} failed={len(failures)}")
        return 1
    print(f"AGENT_EVAL_OK cases={len(cases)} deny={deny}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
