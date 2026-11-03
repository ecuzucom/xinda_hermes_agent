#!/bin/bash
# ============================================================
# hermes_ops.sh - Hermes 的“修复动作”唯一入口（doc/09 §7.2）
#
# 为什么需要它:
#   Hermes 是数字工程师，要能“启动/停止/修复”而不只是看。但把裸 `pkill` 交给
#   一个 LLM 等于在运动链路里开随机断点：安全桥被杀的瞬间，适配层还会按最后一条
#   速度走（等 respawn 的 5s 就是事故窗口）。所以这里只暴露**白名单动作**，
#   危险目标（rosclaw/adapter/fire-exec/nav/heartbeat/patrol）一律拒绝。
#
# 允许的动作（其余一律 REFUSED）:
#   status                       只读：容器 + 宿主单元 + 最近审计
#   health                       host/healthcheck.sh（只报不改）
#   diag                         make diag（容器内最小栈诊断，隔离域）
#   stack start|stop|restart     宿主推理栈 systemd 单元（inspect-stack.service）
#   service restart <name>       仅感知/VLA/诊断/取证四个非运动容器
#   viz start|stop               只启停自己起的 rviz2（按 pid 文件，不用 pkill）
#   patrol start                 一次性巡检任务（compose task profile）
#   logs <patrol|fire|mcp|hil|soak|ops>   只读 tail
#
# 边界:
#   * 任何参数含 shell 元字符或 `..` 直接拒绝（命令注入面）；
#   * 不使用 `pkill -f`；不给“按名字杀进程”的能力；
#   * 每次调用追加一行审计 data/logs/hermes_ops.jsonl（client=hermes）。
#
# 用法: bash host/hermes_ops.sh <action> [sub] [target]
# 退出码: 0 成功 / 2 被白名单拒绝 / 其它为被执行命令的退出码
# ============================================================
set -uo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WS="${INSPECT_WS:-$(cd "$DIR/.." && pwd)}"
AUDIT="${HERMES_OPS_AUDIT:-$WS/data/logs/hermes_ops.jsonl}"
CLIENT="${HERMES_OPS_CLIENT:-hermes}"
VIZ_PID="${HERMES_OPS_VIZ_PID:-/tmp/hermes_ops_viz.pid}"

ACTION="${1:-status}"
SUB="${2:-}"
TARGET="${3:-}"

_audit() {
    local rc="$1"
    python3 - "$AUDIT" "$CLIENT" "$ACTION" "$SUB" "$TARGET" "$rc" <<'PY' || \
        echo "AUDIT_WRITE_FAILED: $AUDIT" >&2
import json
import os
import sys
import time

path, client, action, sub, target, rc = sys.argv[1:7]
os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
with open(path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({
        "ts": round(time.time(), 3), "client": client, "action": action,
        "sub": sub, "target": target, "rc": int(rc),
    }, ensure_ascii=False) + "\n")
PY
}

die() {
    echo "REFUSED: $*" >&2
    _audit 2
    exit 2
}

# 参数只允许 [A-Za-z0-9_-]（动作名与白名单目标都是这种形态）；拒绝注入面。
_guard() {
    local v="$1"
    case "$v" in
        *[!A-Za-z0-9_-]*|*..*) [ -n "$v" ] && die "参数含可疑字符: '$v'" ;;
    esac
}
_guard "$SUB"
_guard "$TARGET"

case "$ACTION" in
status)
    echo "== 容器 =="
    docker ps --format '{{.Names}}\t{{.Status}}' 2>/dev/null \
        | grep -E '^inspect-ros' || echo "  (没有 inspect-ros* 容器在跑)"
    echo "== 宿主单元 =="
    systemctl --user is-active inspect-stack.service 2>/dev/null \
        || echo "  inspect-stack.service 未安装或未启动"
    echo "== 最近审计 =="
    tail -n 3 "$AUDIT" 2>/dev/null || echo "  (还没有 hermes_ops 审计)"
    RC=0
    ;;
health)
    bash "$WS/host/healthcheck.sh"
    RC=$?
    ;;
diag)
    (cd "$WS" && make diag)
    RC=$?
    ;;
stack)
    case "$SUB" in
    start|stop|restart)
        systemctl --user "$SUB" inspect-stack.service
        RC=$?
        [ "$RC" -eq 0 ] || echo "提示: 单元未安装时先跑 host/install_systemd.sh" >&2
        ;;
    *) die "stack 只接受 start|stop|restart（收到 '$SUB'）" ;;
    esac
    ;;
service)
    [ "$SUB" = restart ] || die "service 只接受 restart（收到 '$SUB'）"
    case "$TARGET" in
    perception-fire|perception-thermal|vla|diagnostics|evidence)
        docker restart "inspect-ros-$TARGET"
        RC=$?
        ;;
    rosclaw|adapter|fire-exec|nav|heartbeat|patrol|dock|sensors|description|"")
        die "拒绝重启 '$TARGET': 运动/安全相关容器在运行中重启会在链路里留空窗" \
            "（安全桥被拔掉时适配层仍按最后速度走；见 doc/09 §7.2）"
        ;;
    *) die "未知服务 '$TARGET'（白名单: perception-fire / perception-thermal / vla / diagnostics / evidence）" ;;
    esac
    ;;
viz)
    case "$SUB" in
    start)
        command -v rviz2 >/dev/null 2>&1 || die "rviz2 不在 PATH"
        [ -n "${DISPLAY:-}" ] || die "没有 DISPLAY；远程请看 Foxglove 或 ssh -X"
        if [ -f "$VIZ_PID" ] && kill -0 "$(cat "$VIZ_PID")" 2>/dev/null; then
            die "已有一个 rviz2 在跑（pid $(cat "$VIZ_PID")）"
        fi
        nohup rviz2 >/tmp/hermes_ops_viz.log 2>&1 &
        echo $! >"$VIZ_PID"
        echo "rviz2 started (pid $(cat "$VIZ_PID"), log /tmp/hermes_ops_viz.log)"
        RC=0
        ;;
    stop)
        [ -f "$VIZ_PID" ] || die "没有 pid 记录：只停自己起的 rviz2，不按名字杀进程"
        pid="$(cat "$VIZ_PID")"
        kill "$pid" 2>/dev/null || die "kill $pid 失败（可能已退出）"
        rm -f "$VIZ_PID"
        echo "rviz2 stopped (pid $pid)"
        RC=0
        ;;
    *) die "viz 只接受 start|stop（收到 '$SUB'）" ;;
    esac
    ;;
patrol)
    [ "$SUB" = start ] || die "patrol 只接受 start（收到 '$SUB'）"
    echo "启动一次性巡检（阻塞直到本轮结束；中断请 Ctrl-C，车会按低电/让行规则收尾）"
    (cd "$WS" && docker compose --profile task run --rm patrol)
    RC=$?
    ;;
logs)
    case "$TARGET" in
    patrol) f="$WS/data/logs/patrol_log.jsonl" ;;
    fire) f="$WS/data/logs/fire_audit.jsonl" ;;
    mcp) f="${ROSCLAW_AUDIT_LOG:-$WS/data/logs/mcp_audit.jsonl}" ;;
    hil) f="$WS/data/logs/hil_metrics.json" ;;
    soak) f="$WS/data/logs/soak_metrics.json" ;;
    ops) f="$AUDIT" ;;
    *) die "未知日志 '$TARGET'（patrol/fire/mcp/hil/soak/ops）" ;;
    esac
    [ -f "$f" ] || die "日志不存在: $f"
    tail -n "${HERMES_OPS_TAIL:-20}" "$f"
    RC=$?
    ;;
*)
    die "未知动作 '$ACTION'（白名单见 doc/09 §7.2）"
    ;;
esac

_audit "$RC"
exit "$RC"
