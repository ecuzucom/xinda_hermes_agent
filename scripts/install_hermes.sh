#!/bin/bash
# ============================================================
# install_hermes.sh - 把 host/hermes_config.host.yaml 装到 ~/.hermes/config.yaml
# 幂等: 内容一致则跳过; 不一致先备份 config.yaml.bak.<时间戳> (0600) 再覆盖。
# 默认不重启 gateway (避免打断在线复盘), 只打印重启命令。
# 用法: bash host/install_hermes.sh [--restart] [--profile readonly|reviewer|engineer]
#   --profile 把 host/hermes_profiles/<name>.yaml 的 rosclaw.tools.include 合并进
#   配置（只收窄工具面，不改 mcp_servers）；不传 = 模板原样（等价 engineer）。
# ============================================================
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WS="$(cd "$DIR/.." && pwd)"
SRC="$DIR/hermes_config.host.yaml"
HERMES_BIN="${HERMES_BIN:-hermes}"
RESTART=0
PROFILE=""
MERGED=""
cleanup() { [ -n "$MERGED" ] && rm -f "$MERGED"; }
trap cleanup EXIT

while [ $# -gt 0 ]; do
    case "$1" in
        --restart) RESTART=1; shift ;;
        --profile)
            [ $# -ge 2 ] || { echo "ERROR: --profile 缺值" >&2; exit 2; }
            PROFILE="$2"; shift 2 ;;
        -h|--help)
            sed -n '1,12p' "${BASH_SOURCE[0]}" | sed -e 's/^# \{0,1\}//'
            exit 0 ;;
        *) echo "ERROR: 未知参数 $1" >&2; exit 2 ;;
    esac
done

case "$PROFILE" in
    "") ;;
    readonly|reviewer|engineer) ;;
    *) echo "ERROR: --profile 只允许 readonly|reviewer|engineer（实得 '$PROFILE'）" >&2; exit 2 ;;
esac

[ -f "$SRC" ] || { echo "ERROR: 缺少 $SRC" >&2; exit 1; }
if ! command -v "$HERMES_BIN" >/dev/null 2>&1; then
    echo "ERROR: 未找到 $HERMES_BIN; 先按 doc/02 安装 Hermes" >&2
    exit 1
fi
python3 -c 'import yaml' 2>/dev/null || {
    echo "ERROR: 需要 pyyaml (apt install python3-yaml)" >&2
    exit 1
}

echo "Hermes: $("$HERMES_BIN" --version 2>/dev/null || echo unknown) (pin v0.22.4)"

DEST="$("$HERMES_BIN" config path 2>/dev/null || true)"
[ -n "$DEST" ] || DEST="${HERMES_HOME:-$HOME/.hermes}/config.yaml"
mkdir -p "$(dirname "$DEST")"

# profile 合并：只改 rosclaw.tools.include，其余字段原样保留（含 approvals/memory）。
# 用 python 而不是 sed：YAML 嵌套结构用文本替换必然出错，而且需要顺便自校验。
EFFECTIVE="$SRC"
if [ -n "$PROFILE" ]; then
    PROFILE_FILE="$DIR/hermes_profiles/$PROFILE.yaml"
    [ -f "$PROFILE_FILE" ] || { echo "ERROR: 缺 $PROFILE_FILE" >&2; exit 1; }
    MERGED="$(mktemp "${TMPDIR:-/tmp}/hermes_profile.XXXXXX")"
    python3 - "$SRC" "$PROFILE_FILE" "$MERGED" <<'PY'
import sys
import yaml

src, profile_path, out = sys.argv[1:4]
with open(src, encoding="utf-8") as fh:
    cfg = yaml.safe_load(fh) or {}
with open(profile_path, encoding="utf-8") as fh:
    profile = yaml.safe_load(fh) or {}
include = ((profile.get("rosclaw") or {}).get("tools") or {}).get("include")
if not isinstance(include, list) or not include:
    raise SystemExit(f"profile 缺 rosclaw.tools.include: {profile_path}")
servers = cfg.get("mcp_servers") or {}
if set(servers) != {"rosclaw"}:
    raise SystemExit(f"mcp_servers 必须恰好 rosclaw，实得 {sorted(servers)}")
servers["rosclaw"]["tools"] = {"include": include}
with open(out, "w", encoding="utf-8") as fh:
    yaml.safe_dump(cfg, fh, allow_unicode=True, sort_keys=False)
PY
    EFFECTIVE="$MERGED"
    echo "使用 profile: $PROFILE（rosclaw.tools.include）"
fi

if [ -f "$DEST" ] && cmp -s "$EFFECTIVE" "$DEST"; then
    echo "配置已是最新: $DEST"
else
    if [ -f "$DEST" ]; then
        BAK="$DEST.bak.$(date +%Y%m%d_%H%M%S)"
        cp -p "$DEST" "$BAK"
        chmod 600 "$BAK"
        echo "旧配置已备份: $BAK"
    fi
    install -m 600 "$EFFECTIVE" "$DEST"
    echo "已写入: $DEST"
fi

python3 "$DIR/hermes_config_check.py" "$DEST"

MODEL="${HERMES_OLLAMA_MODEL:-qwen3.5:9b-64k}"
if command -v ollama >/dev/null 2>&1 \
   && ollama list 2>/dev/null | awk 'NR > 1 {print $1}' | grep -Fxq "$MODEL"; then
    echo "Ollama 模型在位: $MODEL"
else
    echo "下一步: bash $WS/host/hermes_ollama_model.sh  # 需要基础模型已在本地"
fi

if [ "$RESTART" = 1 ]; then
    systemctl --user restart hermes-gateway.service
    systemctl --user is-active hermes-gateway.service || true
else
    echo "未自动重启. 生效: systemctl --user restart hermes-gateway.service"
fi
