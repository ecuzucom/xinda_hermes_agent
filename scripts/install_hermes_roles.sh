#!/bin/bash
# ============================================================
# install_hermes_roles.sh - 为 team.yaml 的五个项目角色补齐同名 Hermes profile
# 并安装统一身份契约 config/agents/SOUL.md。
#
# 幂等: profile 已存在则跳过；SOUL 内容一致则跳过，不一致先备份
#       SOUL.md.bak.<时间戳> (0600) 再覆盖。不重启 gateway、不改 config.yaml。
# 用法: bash host/install_hermes_roles.sh [--dry-run] [--skip-soul]
#       [--project-root <部署仓库根>]
#   --dry-run       只打印将执行的 hermes profile create / SOUL 安装动作
#   --skip-soul     只补 profile，不动任何 SOUL.md
#   --project-root  读取 team.yaml/SOUL.md 的仓库根（默认脚本所在仓库）；
#                   从 worktree 部署时指向主仓库，SOUL 里的绝对链接才不会失效
# 环境: HERMES_BIN / HERMES_HOME 可覆盖（默认 hermes / ~/.hermes）
# ============================================================
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WS="$(cd "$DIR/.." && pwd)"
HERMES_BIN="${HERMES_BIN:-hermes}"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
DRY_RUN=0
SKIP_SOUL=0

while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1; shift ;;
        --skip-soul) SKIP_SOUL=1; shift ;;
        --project-root)
            [ $# -ge 2 ] || { echo "ERROR: --project-root 缺值" >&2; exit 2; }
            WS="$(cd "$2" && pwd)" || { echo "ERROR: 目录不存在: $2" >&2; exit 2; }
            shift 2 ;;
        -h|--help)
            sed -n '1,18p' "${BASH_SOURCE[0]}" | sed -e 's/^# \{0,1\}//'
            exit 0 ;;
        *) echo "ERROR: 未知参数 $1" >&2; exit 2 ;;
    esac
done

TEAM="$WS/config/agents/team.yaml"
SOUL="$WS/config/agents/SOUL.md"
AUDIT="$WS/data/logs/hermes_roles_install.jsonl"
[ -f "$TEAM" ] || { echo "ERROR: 缺少 $TEAM" >&2; exit 1; }
[ -f "$SOUL" ] || { echo "ERROR: 缺少 $SOUL" >&2; exit 1; }
python3 -c 'import yaml' 2>/dev/null || {
    echo "ERROR: 需要 pyyaml (apt install python3-yaml)" >&2
    exit 1
}
if [ "$DRY_RUN" -eq 0 ]; then
    command -v "$HERMES_BIN" >/dev/null 2>&1 || {
        echo "ERROR: 未找到 $HERMES_BIN; 先按 doc/02 安装 Hermes" >&2
        exit 1
    }
fi

# team.yaml 是角色真源；缺字段直接失败，避免脚本自己维护第二份名单。
ROLES_TSV="$(python3 - "$TEAM" <<'PY'
import sys
import yaml

with open(sys.argv[1], encoding="utf-8") as fh:
    team = yaml.safe_load(fh) or {}
roles = team.get("roles")
if not isinstance(roles, list) or not roles:
    raise SystemExit("team.yaml 缺 roles 列表")
for role in roles:
    rid = role.get("id")
    name = role.get("name") or rid
    mission = role.get("mission") or ""
    if not rid:
        raise SystemExit("team.yaml 有角色缺 id")
    desc = f"{name}：{mission}" if mission else name
    desc = " ".join(desc.split())
    print(f"{rid}\t{desc}")
PY
)"

echo "Hermes: $("$HERMES_BIN" --version 2>/dev/null || echo unknown) (pin v0.22.4)"
echo "HERMES_HOME: $HERMES_HOME"

# clone 源只决定初始 skills/.env；身份来自 SOUL + 角色提示词，不来自源 profile。
clone_source() {
    case "$1" in
        architect)  echo researcher ;;
        documenter) echo writer ;;
        *)          echo default ;;
    esac
}

CREATED=0
SKIPPED=0
SOULS=0
while IFS=$'\t' read -r role desc; do
    [ -n "$role" ] || continue
    if [ -d "$HERMES_HOME/profiles/$role" ]; then
        echo "SKIP_EXISTING profile=$role"
        SKIPPED=$((SKIPPED + 1))
    else
        source_profile="$(clone_source "$role")"
        if [ ! -d "$HERMES_HOME/profiles/$source_profile" ]; then
            if [ -d "$HERMES_HOME/profiles/default" ]; then
                echo "WARN: 克隆源 $source_profile 不存在，改用 default" >&2
                source_profile=default
            else
                echo "ERROR: 缺克隆源 profile: $source_profile（也没有 default）" >&2
                exit 1
            fi
        fi
        if [ "$DRY_RUN" -eq 1 ]; then
            echo "DRY_RUN create profile=$role source=$source_profile"
        else
            "$HERMES_BIN" profile create "$role" \
                --clone-from "$source_profile" --no-alias --description "$desc"
            [ -d "$HERMES_HOME/profiles/$role" ] || {
                echo "ERROR: profile create 后仍缺 $HERMES_HOME/profiles/$role" >&2
                exit 1
            }
            echo "CREATED profile=$role source=$source_profile"
        fi
        CREATED=$((CREATED + 1))
    fi
done <<< "$ROLES_TSV"

if [ "$SKIP_SOUL" -eq 0 ]; then
    # 相对链接按 config/agents/ 解析并改写成部署机绝对路径，否则装到
    # ~/.hermes/SOUL.md 后所有 "见 doc/09" 都指向不存在的位置。
    TMP_SOUL="$(mktemp "${TMPDIR:-/tmp}/insp_soul.XXXXXX")"
    trap 'rm -f "$TMP_SOUL"' EXIT
    python3 - "$SOUL" "$WS" "$TMP_SOUL" <<'PY'
import os
import re
import sys

src, ws, out = sys.argv[1:4]
with open(src, encoding="utf-8") as fh:
    text = fh.read()

def repl(m):
    label, target = m.group(1), m.group(2)
    if re.match(r"^(?:[a-z]+:|#)", target):
        return m.group(0)
    resolved = os.path.normpath(os.path.join(ws, "config", "agents", target))
    return f"[{label}]({resolved})"

rewritten = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", repl, text)
with open(out, "w", encoding="utf-8") as fh:
    fh.write(rewritten)
PY

    install_soul() {
        target="$1"
        if [ -f "$target" ] && cmp -s "$TMP_SOUL" "$target"; then
            echo "SKIP_EXISTING soul=$target"
            return 0
        fi
        if [ "$DRY_RUN" -eq 1 ]; then
            echo "DRY_RUN install_soul=$target"
            return 0
        fi
        mkdir -p "$(dirname "$target")"
        if [ -f "$target" ]; then
            backup="$target.bak.$(date +%Y%m%d%H%M%S)"
            cp -p "$target" "$backup"
            chmod 600 "$backup"
            echo "BACKUP soul=$backup"
        fi
        install -m 600 "$TMP_SOUL" "$target"
        echo "INSTALLED soul=$target"
        SOULS=$((SOULS + 1))
    }

    install_soul "$HERMES_HOME/SOUL.md"
    while IFS=$'\t' read -r role _desc; do
        [ -n "$role" ] || continue
        install_soul "$HERMES_HOME/profiles/$role/SOUL.md"
    done <<< "$ROLES_TSV"
fi

if [ "$DRY_RUN" -eq 0 ]; then
    missing=0
    while IFS=$'\t' read -r role _desc; do
        [ -n "$role" ] || continue
        [ -d "$HERMES_HOME/profiles/$role" ] || { echo "MISSING profile=$role" >&2; missing=1; }
    done <<< "$ROLES_TSV"
    [ "$missing" -eq 0 ] || exit 1
    mkdir -p "$(dirname "$AUDIT")"
    python3 - "$AUDIT" "$WS" "$CREATED" "$SKIPPED" "$SOULS" <<'PY'
import json
import sys
from datetime import datetime, timezone

path, ws, created, skipped, souls = sys.argv[1:6]
row = {
    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    "action": "install_hermes_roles",
    "project_root": ws,
    "profiles_created": int(created),
    "profiles_existing": int(skipped),
    "souls_installed": int(souls),
}
with open(path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
PY
fi

echo "ROLES_OK roles=$(grep -c $'\t' <<< "$ROLES_TSV") profiles_created=$CREATED profiles_existing=$SKIPPED souls_updated=$SOULS"
