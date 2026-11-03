#!/bin/bash
# fileops_gate.sh — 大批量文件操作与 untracked 目标双门禁
# 实现教训卡 T-LC-FILEOPS-ESCALATE-01 / T-LC-UNTRACKED-GATE-01 的验收标准
# 用法:
#   fileops_gate.sh tracked  <repo_dir> <file...>       # 派单前: 任一目标不在 HEAD → exit 1 (UNTRACKED_TARGET)
#   fileops_gate.sh reconcile <worktree_dir> <dest_dir> # 合入前: D 清单与 dest comm 差集非空 → exit 1
#   fileops_gate.sh yaml     <file...>                   # 配置类产出: safe_load_all 校验, 失败 → exit 1
set -u
cmd="${1:-}"; shift || true
case "$cmd" in
  tracked)
    repo="$1"; shift
    bad=0
    for f in "$@"; do
      git -C "$repo" ls-files --error-unmatch "$f" >/dev/null 2>&1 || { echo "UNTRACKED_TARGET: $f"; bad=1; }
    done
    [ $bad -eq 0 ] && echo "TRACKED_OK"
    exit $bad
    ;;
  reconcile)
    wt="$1"; dest="$2"
    git -C "$wt" status --porcelain | grep "^ D" | sed "s|^ D ||" | sort > /tmp/_gate_d.txt
    find "$wt/$dest" -type f -printf "%f\n" 2>/dev/null | sort > /tmp/_gate_a.txt
    miss=$(comm -23 /tmp/_gate_d.txt /tmp/_gate_a.txt | wc -l)
    cross=$(git -C "$wt" status --porcelain | grep "^ D" | grep -cv "^ D [^/]*$" || true)
    echo "D=$(wc -l < /tmp/_gate_d.txt) ARCHIVED=$(wc -l < /tmp/_gate_a.txt) 未对齐=$miss 非根层删除=$cross"
    [ "$miss" -eq 0 ] && [ "$cross" -eq 0 ] && echo "RECONCILE_OK" || exit 1
    ;;
  yaml)
    for f in "$@"; do
      python3 -c "import yaml,sys; list(yaml.safe_load_all(open(sys.argv[1]))); print('YAML_OK', sys.argv[1])" "$f" || exit 1
    done
    ;;
  *) echo "用法: $0 tracked|reconcile|yaml ..."; exit 2 ;;
esac
