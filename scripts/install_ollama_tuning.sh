#!/usr/bin/env bash
# ============================================================
# install_ollama_tuning.sh — 把文档态的 ollama 调优落成 systemd drop-in
#
# 为什么需要它（2026-11-05 实测）:
#   <ws>/ollama-tuning.conf 写于 2026-10-31，但
#   /etc/systemd/system/ollama.service.d/ 至今不存在，`systemctl cat ollama`
#   里一个 OLLAMA_* 都没有——即那份"依据 12GB 单卡实测"的调优从未生效。
#   后果与本机军团直接相关：64K 上下文的 9B 常驻 11.48GiB/12GiB，
#   keep_alive 缺省 5min 导致反复卸载，冷启动 ~30s 期间客户端打断又触发重载，
#   tick 就落进"加载中被打断 → 重新加载"的死循环。
#
# 为什么要守卫（本脚本与 cp+tee 的唯一区别）:
#   `systemctl restart ollama` 会杀掉在飞的推理。本机 5 个角色 profile + 中枢
#   泳道都指向这个 127.0.0.1:11434，正在 running 的写卡会当场报错并计入
#   failure-limit（连 2 次即自动 block）。所以默认：**有在飞泳道就拒绝重启**，
#   要越过必须由人显式加 --force，且脚本会先把泳道清单打出来。
#
# 用法:
#   sudo bash scripts/install_ollama_tuning.sh            # 空闲时安装并重启
#   sudo bash scripts/install_ollama_tuning.sh --check    # 只报告，不写不重启
#   sudo bash scripts/install_ollama_tuning.sh --no-restart  # 只装文件，不打断在飞泳道
#   sudo bash scripts/install_ollama_tuning.sh --force    # 有泳道在飞也要重启（会打断）
#
# 退出码: 0 成功 / 2 前置条件不满足 / 3 有在飞泳道且要重启但未加 --force / 非 0 为 systemctl 的
# ============================================================
set -uo pipefail

# 本机工作根：与 scripts/legion_check.py / legion_preflight.py 同口径（WS_ROOT 覆盖）
WS_ROOT="${WS_ROOT:-/tools/workspace}"
SRC="${OLLAMA_TUNING_SRC:-$WS_ROOT/ollama-tuning.conf}"
DIR="${OLLAMA_TUNING_DIR:-/etc/systemd/system/ollama.service.d}"
DST="$DIR/tuning.conf"
UNIT="ollama"
BOARDS="${OLLAMA_TUNING_BOARDS:-inspect-robot-ws xinda-zy yiye-main hermes-agent}"

CHECK_ONLY=0
DO_RESTART=1
FORCE=0
for a in "$@"; do
    case "$a" in
        --check) CHECK_ONLY=1 ;;
        --no-restart) DO_RESTART=0 ;;
        --force) FORCE=1 ;;
        *) echo "未知参数: $a（可用 --check / --no-restart / --force）" >&2; exit 2 ;;
    esac
done

fail() { echo "OLLAMA_TUNING_FAIL: $*" >&2; exit "${2:-2}"; }

[ -e "$SRC" ] || fail "缺调优源文件 $SRC（设 OLLAMA_TUNING_SRC 指向真实 drop-in 内容）" 2

# 1) 源文件必须真带这七个环境变量——缺任何一个都说明抄的是文档而非调优
NEED=(OLLAMA_KEEP_ALIVE OLLAMA_FLASH_ATTENTION OLLAMA_KV_CACHE_TYPE
      OLLAMA_NUM_PARALLEL OLLAMA_MAX_LOADED_MODELS CUDA_VISIBLE_DEVICES
      OLLAMA_MAX_QUEUE)
missing=""
for v in "${NEED[@]}"; do
    grep -q "Environment=\"$v=" "$SRC" || missing="$missing $v"
done
[ -z "$missing" ] || fail "调优源缺环境变量定义:$missing" 2

# 2) 在飞泳道守卫
running_cards=""
busy=0
for b in $BOARDS; do
    st=$(hermes kanban --board "$b" stats 2>/dev/null \
         | grep -E '^[[:space:]]*running[[:space:]]+[0-9]+' | grep -oE '[0-9]+$')
    st="${st:-0}"
    if [ "$st" -gt 0 ]; then
        busy=$((busy + st))
        titles=$(hermes kanban --board "$b" list --status running 2>/dev/null \
                 | head -6 | cut -c1-90)
        running_cards="$running_cards
[$b] running=$st
$titles"
    fi
done

echo "调优源: $SRC"
echo "目标:   $DST"
echo "在飞泳道总数: $busy"
if [ "$busy" -gt 0 ]; then
    echo "--- 正在推理的卡（重启会当场打断）---$running_cards"
    echo "-------------------------------------------"
fi

if [ "$CHECK_ONLY" -eq 1 ]; then
    echo "OLLAMA_TUNING_CHECK src_ok=1 unit_installed=$([ -f "$DST" ] && echo 1 || echo 0) running_lanes=$busy"
    exit 0
fi

case "$DIR" in
    /etc/*) [ "$(id -u)" -eq 0 ] \
        || fail "写 $DIR 与重启 $UNIT 需要 root：请用 sudo bash $0" 2 ;;
esac

if [ "$busy" -gt 0 ] && [ "$FORCE" -eq 0 ] && [ "$DO_RESTART" -eq 1 ]; then
    echo "有 $busy 张卡在飞，默认不重启。想先把文件装上等空闲再起，加 --no-restart；" \
         "确认要打断这些泳道则加 --force。" >&2
    exit 3
fi

# 3) 安装（已存在的 drop-in 先备份，别覆盖别人调过的值）
mkdir -p "$DIR"
if [ -f "$DST" ]; then
    bak="$DST.bak-$(date +%Y%m%d_%H%M%S)"
    cp -p "$DST" "$bak"
    echo "BACKUP 既有 drop-in -> $bak"
fi
cp "$SRC" "$DST"
chmod 644 "$DST"
systemctl daemon-reload
echo "INSTALLED $DST"

if [ "$DO_RESTART" -eq 0 ]; then
    echo "OLLAMA_TUNING_INSTALLED restarted=0（下次 $UNIT 重启才生效）"
    exit 0
fi

systemctl restart "$UNIT" || fail "systemctl restart $UNIT 失败" 1
echo "RESTARTED unit=$UNIT"

# 4) 复算：服务端活着 + 七个变量真的进了 unit + 模型能重新装载
for _ in $(seq 1 30); do
    curl -s -m 5 -o /dev/null http://127.0.0.1:11434/api/tags && break
    sleep 2
done
curl -s -m 5 -o /dev/null http://127.0.0.1:11434/api/tags \
    || fail "ollama 起来后 /api/tags 仍不可达" 1

envline=$(systemctl show "$UNIT" -p Environment)
notin=""
for v in "${NEED[@]}"; do
    printf '%s' "$envline" | grep -q "$v=" || notin="$notin $v"
done
[ -z "$notin" ] || fail "unit 生效环境里仍缺:$notin" 1

printf 'OLLAMA_TUNING_OK installed=%s restarted=1 boards_busy=%s\n' "$DST" "$busy"
echo "复算口径: systemctl cat $UNIT | grep Environment; curl -s 127.0.0.1:11434/api/ps"
