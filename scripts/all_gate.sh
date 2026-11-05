#!/usr/bin/env bash
# 本仓五联门禁：一条命令复算全部合格判据（push/发布前必跑）
# 五联 = secret_scan → pytest → agentops.evals.run(v1) → legion_check → legion_preflight
set -uo pipefail
cd "$(dirname "$0")/.."
rc=0
python3 scripts/secret_scan.py . || rc=1
python3 -m pytest tests/ -q || rc=1
python3 -m agentops.evals.run >/dev/null 2>&1 && echo "AGENT_EVAL_OK" || { echo "AGENT_EVAL_FAIL"; rc=1; }
python3 scripts/legion_check.py || rc=1
python3 scripts/legion_preflight.py || rc=1
[ $rc -eq 0 ] && echo "ALL_GATE_OK" || echo "ALL_GATE_FAIL"
exit $rc
