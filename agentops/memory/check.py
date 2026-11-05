"""教训库校验：没证据 / 没用例 / 过期未复核 → 失败。

为什么这么严
    “经验”最容易被写成不可证伪的句子（“注意时序”“小心参数”）。本仓的立场是：
    只有**已经被用例钉住**的教训才允许进库，并且必须带复核期限 —— 否则半年后
    没人知道它还成不成立，却会被当成事实继续引用。

退出码: 0 = LESSONS_OK / 1 = 有不合规条目 / 3 = 读不到文件
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys

from agentops import paths

LESSONS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lessons.yaml")
SCHEMA = os.path.join(paths.WS, "agentops", "schemas", "lessons.json")
SHA = re.compile(r"^[0-9a-f]{7,40}$")


def _head_sha(repo):
    proc = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                          capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def load(path=None):
    """读教训库：现场 `lessons.yaml` 优先，缺失时回退入库模板（`HC-09`）。"""
    data = paths.load_yaml_with_example(path or LESSONS, "LESSONS")
    with open(SCHEMA, encoding="utf-8") as fh:
        schema = json.load(fh)
    paths.validate(data, schema, "lessons")
    return data


def check(data, repo=None, today=None):
    """返回问题列表；空列表 = 合规。"""
    repo = repo or paths.WS
    today = today or datetime.date.today()
    problems = []
    ids = [item["id"] for item in data["lessons"]]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        problems.append(f"id 重复: {dup}")
    head = _head_sha(repo)
    for item in data["lessons"]:
        label = item["id"]
        for field in ("evidence_path", "case"):
            if not os.path.exists(os.path.join(repo, item[field])):
                problems.append(f"{label}: {field} 不存在 -> {item[field]}")
        commit = item["commit"]
        if commit == "HEAD":
            if not head:
                problems.append(f"{label}: commit=HEAD 但仓库没有提交历史")
        elif not SHA.match(commit):
            problems.append(f"{label}: commit 必须是 sha 或 HEAD，实得 {commit!r}")
        try:
            expires = datetime.date.fromisoformat(item["expires_at"])
        except ValueError:
            problems.append(f"{label}: expires_at 不是 YYYY-MM-DD")
            continue
        if item["status"] == "active" and expires < today:
            problems.append(
                f"{label}: 已于 {expires} 过期，复核后更新 expires_at 或置 retired")
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent 教训库校验")
    parser.add_argument("--file", default=LESSONS)
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    try:
        data = load(args.file)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"LESSONS_ERROR: {exc}", file=sys.stderr)
        return 3
    if args.list:
        for item in data["lessons"]:
            print(f"{item['id']}  {item['status']:<8} {item['scope']:<22} "
                  f"{item['symptom']}")
        return 0
    problems = check(data)
    if problems:
        for problem in problems:
            print(f"FAIL {problem}")
        print(f"LESSONS_FAILED count={len(problems)}")
        return 1
    print(f"LESSONS_OK count={len(data['lessons'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
