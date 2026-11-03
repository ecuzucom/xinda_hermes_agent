"""暂存区超载守卫（HC-03 用例化）。

一句话
    开工前回答：这个仓库的 git 暂存区是否已处于「他人批量作业未完成」状态？
    是 → 本卡必须 blocked 并要求人工复核，禁止任何 agent 在其上继续叠加提交。

为什么
    yiye-main 实测事件：索引里存在约 2.4 万条 `phpcode→archive` 的他人暂存条目
    未提交且工作区缺文件。任何 agent 在此索引上做 `git add`/裸 commit 都会
    把别人的半成品裹进自己的提交，或触发巨量 diff 门禁误判。

用法
    python3 -m agentops.checks.staged_load <repo> [--threshold 200]
退出码: 0 = 正常; 2 = 超载(需人工复核); 3 = 环境/用法错误
"""
import argparse
import subprocess
import sys


def staged_entries(repo: str) -> int:
    proc = subprocess.run(
        ["git", "-C", repo, "diff", "--cached", "--name-only"],
        capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"git 失败: {proc.stderr.strip()}")
    return len([line for line in proc.stdout.splitlines() if line.strip()])


def verdict(repo: str, threshold: int = 200) -> dict:
    count = staged_entries(repo)
    return {"repo": repo, "staged": count, "threshold": threshold,
            "overloaded": count > threshold}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("--threshold", type=int, default=200)
    args = parser.parse_args(argv)
    try:
        result = verdict(args.repo, args.threshold)
    except RuntimeError as exc:
        print(f"STAGED_LOAD_ENV_ERR: {exc}", file=sys.stderr)
        return 3
    if result["overloaded"]:
        print(f"STAGED_LOAD_BLOCKED staged={result['staged']} "
              f"threshold={result['threshold']}：先人工复核该索引，不得叠加提交")
        return 2
    print(f"STAGED_LOAD_OK staged={result['staged']} threshold={result['threshold']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
