#!/usr/bin/env bash
# 虚构示例项目 robot-belt 的门禁脚本（无人值守、可复算、退出码即结论）。
# 用法: bash gate/gates.sh [repo_dir]
# 约定: 门禁命令由 projects.yaml 的 gates 列表显式声明，中枢不猜构建方式；
#       本脚本演示"三条够用的门禁"该怎么写——静态可编译、测试全绿、分层契约不破。
set -uo pipefail
REPO="${1:-.}"
cd "$REPO"

fail=0
run() {
  local name="$1"; shift
  local started=$(date +%s)
  if "$@" >/tmp/belt_gate_$$.log 2>&1; then
    echo "PASS  $name  ($(( $(date +%s) - started ))s)"
  else
    echo "FAIL  $name  exit=$?  ($(( $(date +%s) - started ))s)"
    sed -n '1,20p' /tmp/belt_gate_$$.log        # 原样保留失败输出，不写"看起来没问题"
    fail=1
  fi
  rm -f /tmp/belt_gate_$$.log
}

run compileall  python3 -m compileall -q src
run pytest      python3 -m pytest tests -q
run layering    python3 -m pytest tests/static/test_layering.py -q

# 红线：门禁里绝不允许出现跳过测试的写法（guard 的 redlines 同样会命中它）
# 三个刻意的写法细节：
#   1. 模式串拆成相邻字面量拼出来——否则本脚本会被自己的模式命中（扫描器不自扫，
#      与 scripts/check_secrets.py 的正则里不写真凭据是同一条口径）；
#   2. 只扫可执行门禁代码（*.sh / Makefile）；policies.yaml 里的模式字面量是**数据**，
#      它是否被绕过由 guard 在 diff 层判定，不在这里重复扫一遍；
#   3. 目录先探测再扫，缺目录不产生 grep 退出码 2（那会把"没东西可扫"混成"扫过了"）。
A='Dskip''Tests'; C='--no-''verify'
SKIP_RE="${A}|-Dmaven[.]test[.]skip=true|${C}"
targets=()
for d in gate ci scripts; do [ -d "$d" ] && targets+=("$d"); done
if [ "${#targets[@]}" -gt 0 ] \
   && grep -rnoE --include='*.sh' --include='Makefile' -e "$SKIP_RE" "${targets[@]}"; then
  echo "FAIL  gate-integrity  门禁脚本里出现跳过测试的写法"
  fail=1
else
  echo "PASS  gate-integrity"
fi

[ $fail -eq 0 ] && echo "GATES_OK" || echo "GATES_FAILED"
exit $fail
