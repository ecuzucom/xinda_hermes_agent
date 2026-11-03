"""教训库：校验 + 候选沉淀 + 晋升（项目无关版，移植自 agentops/memory）。

立场不变：只有**已经被用例钉住**的教训才允许进正式库，且必须带复核期限。
自动闭环流程：
    extract 产出候选(state/<pid>/lesson_candidates.jsonl)
    → loop 为候选生成"补回归用例"任务卡(auto 级)
    → 用例合并后 promote() 把候选写进 lessons.yaml（带证据与用例路径）。
候选去重按 symptom 归一化哈希，防止同一坑每天入库一次。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import os
import re
import sys

from agentops_hub import util

SHA = re.compile(r"^[0-9a-f]{7,40}$")


def load(path: str) -> dict:
    data = util.load_yaml(path, required=False)
    if not data:
        data = {"version": "1.0", "lessons": []}
    util.validate(data, util.load_schema("lessons.json"), "lessons")
    return data


def check(data: dict, repo: str, today=None) -> list:
    """返回问题列表；空列表 = 合规。"""
    today = today or datetime.date.today()
    problems = []
    ids = [item["id"] for item in data["lessons"]]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        problems.append(f"id 重复: {dup}")
    head = util.head_sha(repo)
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


def candidate_key(symptom: str) -> str:
    norm = re.sub(r"\s+", "", symptom).lower()
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


def candidates_path(pid: str) -> str:
    return os.path.join(util.STATE, pid, "lesson_candidates.jsonl")


def add_candidate(pid: str, cand: dict) -> bool:
    """追加候选；同 symptom 已有候选/正式条目则跳过。返回是否新增。"""
    for field in ("symptom", "root_cause", "fix"):
        if not cand.get(field):
            raise ValueError(f"候选缺字段 {field}")
    key = candidate_key(cand["symptom"])
    existing, _ = util.read_jsonl(candidates_path(pid))
    if any(candidate_key(c.get("symptom", "")) == key for c in existing):
        return False
    row = dict(cand)
    row.update({"key": key, "project": pid,
                "ts": datetime.datetime.now().isoformat(timespec="seconds"),
                "status": "candidate"})
    util.append_jsonl(candidates_path(pid), row)
    return True


def pending_candidates(pid: str) -> list:
    """同 key 取最后一条状态；已 promoted 的不再重复排卡。"""
    rows, _ = util.read_jsonl(candidates_path(pid))
    latest: dict = {}
    for r in rows:
        if r.get("key"):
            latest[r["key"]] = r
    return [r for r in latest.values() if r.get("status") == "candidate"]


def promote(pid: str, lessons_file: str, key: str, case: str,
            evidence: str, commit: str = "HEAD",
            review_days: int = 180) -> str:
    """候选晋升进正式库：必须已有钉住它的用例与证据文件。"""
    rows, _ = util.read_jsonl(candidates_path(pid))
    target = next((r for r in rows if r.get("key") == key), None)
    if target is None:
        raise KeyError(f"候选不存在: {key}")
    data = load(lessons_file)
    next_num = 1 + max([int(re.sub(r"\D", "", i["id"]) or 0)
                        for i in data["lessons"]] or [0])
    lid = f"L-{next_num:03d}"
    expires = (datetime.date.today()
               + datetime.timedelta(days=review_days)).isoformat()
    data["lessons"].append({
        "id": lid,
        "symptom": target["symptom"],
        "root_cause": target["root_cause"],
        "fix": target["fix"],
        "evidence_path": evidence,
        "case": case,
        "commit": commit,
        "expires_at": expires,
        "scope": target.get("scope", "general"),
        "status": "active",
    })
    data["updated"] = datetime.date.today().isoformat()
    util.dump_yaml(lessons_file, data)
    # 标记候选已晋升（追加一条同 key 的 promoted 记录，读取侧取最后状态）
    util.append_jsonl(candidates_path(pid),
                      {"key": key, "status": "promoted", "lesson": lid,
                       "symptom": target["symptom"],
                       "ts": datetime.datetime.now().isoformat(timespec="seconds")})
    return lid


def main(argv=None):
    parser = argparse.ArgumentParser(description="agentops_hub 教训库")
    parser.add_argument("--file", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    try:
        data = load(args.file)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"LESSONS_ERROR: {exc}", file=sys.stderr)
        return 3
    if args.list:
        for item in data["lessons"]:
            print(f"{item['id']}  {item['status']:<8} {item['scope']:<20} "
                  f"{item['symptom']}")
        return 0
    problems = check(data, args.repo)
    if problems:
        for problem in problems:
            print(f"FAIL {problem}")
        print(f"LESSONS_FAILED count={len(problems)}")
        return 1
    print(f"LESSONS_OK count={len(data['lessons'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())