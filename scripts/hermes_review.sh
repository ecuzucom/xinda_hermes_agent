#!/bin/bash
# ============================================================
# hermes_review.sh - 以 Hermes 做一次有界复盘 (不自动卸载共享模型)
# 前置: ~/.hermes/config.yaml 已安装; Ollama 就绪且模型在位;
#       vLLM 未占用 GPU (ALLOW_GPU_SHARE=1 可强行跳过)。
# 用法: bash host/hermes_review.sh "结合 data/logs/hil_metrics.json 给出复盘"
#       HERMES_REVIEW_TIMEOUT=600 bash host/hermes_review.sh "..."
# 说明: 用 `hermes chat -q --oneshot`, 非 -z; -z 会 auto-bypass approvals。
# ============================================================
set -uo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG="${HERMES_CONFIG:-${HERMES_HOME:-$HOME/.hermes}/config.yaml}"
HERMES_BIN="${HERMES_BIN:-hermes}"
TIMEOUT="${HERMES_REVIEW_TIMEOUT:-600}"

if [ -z "${*:-}" ]; then
    echo "用法: bash host/hermes_review.sh \"<复盘问题>\"" >&2
    exit 2
fi
if ! command -v "$HERMES_BIN" >/dev/null 2>&1; then
    echo "ERROR: 未找到 $HERMES_BIN" >&2
    exit 1
fi
if [ ! -f "$CFG" ]; then
    echo "ERROR: 缺 $CFG; 先跑 bash host/install_hermes.sh" >&2
    exit 1
fi
python3 "$DIR/hermes_config_check.py" "$CFG" || exit 1

MODEL="$(python3 - "$CFG" <<'PY'
import sys, yaml
cfg = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
print((cfg.get("model") or {}).get("default") or "")
PY
)"
if [ -z "$MODEL" ]; then
    echo "ERROR: 配置里没有 model.default" >&2
    exit 1
fi

TAGS="$(curl -sf -m 5 http://127.0.0.1:11434/api/tags 2>/dev/null || true)"
if [ -z "$TAGS" ]; then
    echo "ERROR: Ollama 不可达 (127.0.0.1:11434); 先 systemctl start ollama" >&2
    exit 1
fi
if ! printf '%s' "$TAGS" | python3 -c '
import json, sys
want = sys.argv[1]
names = {m.get("name") for m in json.load(sys.stdin).get("models", [])}
raise SystemExit(0 if want in names else 1)
' "$MODEL"; then
    echo "ERROR: Ollama 缺模型 $MODEL; 跑 bash host/hermes_ollama_model.sh" >&2
    exit 1
fi

if [ "${ALLOW_GPU_SHARE:-0}" != 1 ]; then
    for port in "${TEXT_PORT:-8000}" "${VL_PORT:-8001}"; do
        if curl -sf -m 2 -o /dev/null "http://127.0.0.1:$port/v1/models"; then
            echo "GPU_BUSY_VLLM: 127.0.0.1:$port 有 vLLM;" \
                 "先 stop 主栈, 或 ALLOW_GPU_SHARE=1" >&2
            exit 1
        fi
    done
fi

echo "Hermes 复盘: model=$MODEL timeout=${TIMEOUT}s cwd=$DIR/.."
set +e
timeout "$TIMEOUT" "$HERMES_BIN" chat -q "$*" --oneshot -Q
rc=$?
set -e
if [ "$rc" = 124 ]; then
    echo "TIMEOUT: ${TIMEOUT}s 未完成" >&2
elif [ "$rc" != 0 ]; then
    echo "ERROR: hermes 退出码 $rc" >&2
fi

if command -v ollama >/dev/null 2>&1; then
    echo "--- ollama ps (模型不会自动卸载) ---"
    ollama ps 2>/dev/null || true
    echo "释放显存: ollama stop $MODEL"
fi
exit "$rc"
