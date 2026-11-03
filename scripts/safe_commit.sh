#!/usr/bin/env bash
# 纪律守卫：在共享工作区（存在他人 staged/未提交改动）中提交，必须显式列出路径。
# 用法: scripts/safe_commit.sh -m "msg" -- path1 path2 ...
# 教训来源: L-CAND-1 (2026-11-03, backlog 登记提交险些裹入他人 staged .gitignore)
set -euo pipefail
if [[ $# -lt 3 ]]; then
  echo "SAFE_COMMIT_FAIL: 需要 -m <msg> -- <至少一个显式路径>。禁止裸 git commit。" >&2
  exit 2
fi
args=("$@")
sep=-1
for i in "${!args[@]}"; do [[ "${args[$i]}" == "--" ]] && sep=$i; done
if [[ $sep -lt 0 || $sep -ge $((${#args[@]}-1)) ]]; then
  echo "SAFE_COMMIT_FAIL: 缺少 -- 分隔或路径列表为空。" >&2
  exit 2
fi
staged_all=$(git diff --cached --name-only)
paths=("${args[@]:$((sep+1))}")
overlap=0
for f in $staged_all; do
  for p in "${paths[@]}"; do
    [[ "$f" == "$p" || ( -n "$p" && "$f" == "$p"/* ) ]] && overlap=1 && break
  done
done
if [[ $overlap -eq 0 && -n "$staged_all" ]]; then
  echo "SAFE_COMMIT_WARN: 暂存区有非本卡路径且未被 pathspec 覆盖——确认它们属于你。" >&2
  echo "  foreign-ish staged: $(echo "$staged_all" | head -5) ..." >&2
fi
git commit "${args[@]}"
echo "SAFE_COMMIT_OK"
