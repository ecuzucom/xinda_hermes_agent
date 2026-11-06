#!/usr/bin/env bash
# ============================================================
# install_front_tick_cron.sh — 把某条战线的 cron tick 从「提示词档」换成「script 档」
#
# 换档换的是什么（2026-11-05 实测）:
#   提示词档 = 每天定时把一段自然语言塞给 LLM，让它自己读台账、自己决定派不派单。
#   没有 flock（两次 tick 重叠会各派一张），没有去重（同名卡重复建），
#   台账口径全靠提示词自律，改一次纪律要改 N 份提示词。
#   script 档 = cron 只敲一次 host/agent_loop_tick.py：选卡、flock 单实例、
#   按 [卡号] 去重、审计 JSONL 都在脚本里，派出去的单交给 kanban dispatcher。
#
# 只做「替换」不做「新增」:
#   两条同刻度的 tick 会把单 GPU 的泳道超售（NUM_PARALLEL=1 + 64K ⇒ 事实并发=1），
#   连 2 次失败还会触发 failure-limit 自动 block。所以拆掉 hermes 侧的提示词作业，
#   再装 OS crontab 一行；两边都留备份，可回滚。
#
# 用法:
#   bash scripts/install_front_tick_cron.sh --project-root <repo> --dry-run
#   bash scripts/install_front_tick_cron.sh --project-root <repo> --apply \
#        --job-name <hermes 提示词作业名>
#   bash scripts/install_front_tick_cron.sh --project-root <repo> --rollback
#
# 退出码: 0 成功 / 2 前置条件不满足 / 1 安装或回读失败
# ============================================================
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PROJECT_ROOT="$DEFAULT_ROOT"
JOB_NAME=""
MODE="check"
SCHEDULE=""

while [ $# -gt 0 ]; do
    case "$1" in
        --project-root)
            [ $# -ge 2 ] || { echo "ERROR: --project-root 缺值" >&2; exit 2; }
            PROJECT_ROOT="$2"; shift 2 ;;
        --job-name)
            [ $# -ge 2 ] || { echo "ERROR: --job-name 缺值" >&2; exit 2; }
            JOB_NAME="$2"; shift 2 ;;
        --schedule)
            [ $# -ge 2 ] || { echo "ERROR: --schedule 缺值（5 段 cron）" >&2; exit 2; }
            SCHEDULE="$2"; shift 2 ;;
        --dry-run) MODE="dry-run"; shift ;;
        --apply) MODE="apply"; shift ;;
        --rollback) MODE="rollback"; shift ;;
        -h|--help)
            sed -n '1,28p' "${BASH_SOURCE[0]}" | sed -e 's/^# \{0,1\}//'
            exit 0 ;;
        *) echo "ERROR: 未知参数 $1" >&2; exit 2 ;;
    esac
done

fail() { echo "TICK_CRON_FAIL: $*" >&2; exit "${2:-2}"; }

PROJECT_ROOT="$(cd "$PROJECT_ROOT" 2>/dev/null && pwd)" \
    || fail "project root 不存在" 2
SLUG="$(basename "$PROJECT_ROOT" | tr -c 'a-zA-Z0-9_-' '-' | sed 's/^-*//;s/-*$//')"
TICK="$PROJECT_ROOT/host/agent_loop_tick.py"
WRAPPER="$PROJECT_ROOT/host/hermes_kanban_submit.sh"
BACKLOG="$PROJECT_ROOT/agentops/loop/backlog.yaml"
LOG_DIR="$PROJECT_ROOT/data/logs"
MARKER="# LEGION-TICK $SLUG"
CRON_BAK_DIR="$LOG_DIR/cron"

[ -f "$TICK" ] || fail "缺 $TICK（先跑 host/ 的 vendoring）" 2
[ -f "$BACKLOG" ] || fail "缺现场台账 $BACKLOG" 2
[ -x "$WRAPPER" ] || fail "缺可执行派单入口 $WRAPPER" 2

# cron 的 PATH 只有 /usr/bin:/bin，而 hermes 常装在 nvm 的 bin 下 ⇒ 裸 cron 行
# 每次都是「找不到 hermes 可执行文件」。本机那条 INSP agent-loop-tick 就是这样
# 静默死了 54 次（日志 2026-11-05 仍在报）。所以派单行必须自带解析好的绝对路径，
# 不能指望登录 shell 的 PATH。
HERMES_BIN="${INSP_HERMES_BIN:-$(command -v hermes || true)}"
[ -n "$HERMES_BIN" ] && [ -x "$HERMES_BIN" ] \
    || fail "找不到 hermes 可执行文件（cron 行需要绝对路径；装完 nvm 会话里跑本脚本，或显式给 INSP_HERMES_BIN）" 2

if [ "$MODE" = "rollback" ]; then
    latest="$(ls -1t "$CRON_BAK_DIR" 2>/dev/null | grep "^crontab.$SLUG" | head -1)"
    [ -n "$latest" ] || fail "找不到 $CRON_BAK_DIR 下本战线的 crontab 备份" 2
    crontab "$CRON_BAK_DIR/$latest"
    if crontab -l | grep -Fq "$MARKER"; then
        echo "ROLLBACK_WARN: 还原后仍能看到 marker，说明备份本身已含新行"
    fi
    echo "TICK_CRON_ROLLED_BACK from=$CRON_BAK_DIR/$latest"
    echo "hermes 提示词作业要一并恢复：$CRON_BAK_DIR/job.$SLUG.prompt.txt 与 list.txt 是原样快照"
    exit 0
fi

# 1) 先干跑一次 tick：只读台账与看板，不建卡；出错就不该把它交给 cron
smoke="$(cd "$PROJECT_ROOT" && python3 "$TICK" --project-root "$PROJECT_ROOT" --dry-run 2>&1)"
case "$smoke" in
    *ERROR*|*Traceback*) fail "tick 干跑失败，先修再装：$(printf '%s' "$smoke" | tail -3)" 1 ;;
esac
echo "SMOKE_OK $(printf '%s' "$smoke" | head -1)"

# 2) 找到要替换掉的 hermes 提示词作业（按名字，不按位置）
JOB_ID=""
JOB_SCHEDULE=""
if [ -n "$JOB_NAME" ]; then
    # 用 python 而不是 awk 的区间量词：这台机器的 awk 未必支持 {12}，静默匹配不上
    # 就会变成"提示词档没拆掉、script 档又装上"的双 tick。
    parsed="$(hermes cron list --all 2>/dev/null | python3 -c '
import re
import sys
want = sys.argv[1]
ident = name = sched = ""
for line in sys.stdin:
    hit = re.match(r"^\s+([0-9a-f]{6,})\s+\[", line)
    if hit:
        ident, name, sched = hit.group(1), "", ""
    key, sep, val = line.strip().partition(":")
    if sep and ident:
        if key == "Name":
            name = val.strip()
        elif key == "Schedule" and not sched:
            sched = val.strip()
            if name == want:
                print(ident + "|" + sched)
                sys.exit()
' "$JOB_NAME")"
    if [ -n "$parsed" ]; then
        JOB_ID="${parsed%%|*}"
        JOB_SCHEDULE="${parsed#*|}"
    else
        echo "WARN: 没找到名为 $JOB_NAME 的 hermes 作业（可能已被换档）" >&2
    fi
    if [ -n "$SCHEDULE" ] && [ -n "$JOB_SCHEDULE" ] && [ "$SCHEDULE" != "$JOB_SCHEDULE" ]; then
        echo "NOTE: 用 --schedule '$SCHEDULE' 覆盖作业原刻度 '$JOB_SCHEDULE'"
    fi
    [ -n "$SCHEDULE" ] || SCHEDULE="$JOB_SCHEDULE"
fi
[ -n "$SCHEDULE" ] || fail "没拿到刻度：给 --job-name 让脚本读原刻度，或显式 --schedule" 2
printf '%s\n' "$SCHEDULE" | grep -Eq '^[^ ]+( +[^ ]+){4}$' \
    || fail "刻度不是 5 段 cron: '$SCHEDULE'" 2

LINE="$SCHEDULE INSP_HERMES_BIN='$HERMES_BIN' /usr/bin/python3 $TICK --project-root $PROJECT_ROOT >> $LOG_DIR/agent_loop_tick.cron.log 2>&1 $MARKER"
echo "刻度: $SCHEDULE"
echo "将写入: $LINE"
[ -n "$JOB_ID" ] && echo "将移除 hermes 作业: $JOB_ID ($JOB_NAME)"

if [ "$MODE" = "dry-run" ]; then
    echo "TICK_CRON_DRY_RUN slug=$SLUG job_id=${JOB_ID:-none}"
    exit 0
fi

mkdir -p "$LOG_DIR" "$CRON_BAK_DIR" || fail "建 $CRON_BAK_DIR 失败" 1

# 3) 快照要删掉的东西：hermes 作业原文 + 当前 crontab
if [ -n "$JOB_ID" ]; then
    hermes cron list --all > "$CRON_BAK_DIR/list.$SLUG.$(date +%Y%m%d_%H%M%S).txt" 2>/dev/null
    python3 - "$JOB_ID" "$CRON_BAK_DIR/job.$SLUG.prompt.txt" <<'PY' || echo "WARN: 作业提示词快照失败" >&2
import io, json, os, sys
job_id, dst = sys.argv[1], sys.argv[2]
home = os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
jobs = json.load(io.open(os.path.join(home, "cron", "jobs.json"), encoding="utf-8"))
if isinstance(jobs, dict):
    jobs = jobs.get("jobs") or list(jobs.values())
for job in jobs or []:
    if isinstance(job, dict) and str(job.get("id", "")).startswith(job_id):
        io.open(dst, "w", encoding="utf-8").write(
            "name: %s\nschedule: %s\nprompt:\n%s\n"
            % (job.get("name"), job.get("schedule"), job.get("prompt")))
        os.chmod(dst, 0o600)
        print("SNAPSHOT job=%s" % job_id)
        break
else:
    sys.exit(1)
PY
    [ -s "$CRON_BAK_DIR/job.$SLUG.prompt.txt" ] \
        || fail "作业 $JOB_ID 的提示词没快照成功，拒绝删除（删了就回不去）" 1
    hermes cron remove "$JOB_ID" || fail "hermes cron remove $JOB_ID 失败" 1
    if hermes cron list --all 2>/dev/null | grep -q "$JOB_ID"; then
        fail "回读仍能看到作业 $JOB_ID，删除没生效" 1
    fi
    echo "REMOVED hermes_job=$JOB_ID name=${JOB_NAME}"
fi

CURRENT="$(mktemp "${TMPDIR:-/tmp}/crontab.current.XXXXXX")"
NEW="$(mktemp "${TMPDIR:-/tmp}/crontab.new.XXXXXX")"
trap 'rm -f "$CURRENT" "$NEW"' EXIT
crontab -l 2>/dev/null > "$CURRENT" || true
# 拆的是「同一 project-root 的全部 tick 行」，不是只拆自己 marker 的那条：
# 本机有两个各自幂等的安装器（本脚本的 '# LEGION-TICK <slug>' 与
# inspect_robot_ws/host/install_agent_loop_tick.sh 的 '# INSP agent-loop-tick'），
# 互不知情 → 同一战线能装出两条 */30，两条共用同一把 flock（锁路径取自 --project-root），
# 结果后装的那条每轮吃 LOCKED，且对 --rollback 不可见。
python3 - "$CURRENT" "$MARKER" "$PROJECT_ROOT" > "$NEW" <<'PY'
import sys

src, marker, root = sys.argv[1], sys.argv[2], sys.argv[3].rstrip("/")
kept, dropped = [], []
with open(src, encoding="utf-8") as fh:
    for raw in fh.read().splitlines():
        if marker in raw or (
            "# INSP agent-loop-tick" in raw
            and ("--project-root %s " % root) in (raw + " ")
        ):
            dropped.append(raw)
            continue
        kept.append(raw)
print("\n".join(kept))
if dropped:
    print("STRIPPED_LEGACY_TICK lines=%d" % len(dropped), file=sys.stderr)
PY
printf '%s\n' "$LINE" >> "$NEW"

BAK="$CRON_BAK_DIR/crontab.$SLUG.$(date +%Y%m%d_%H%M%S)"
cp -p "$CURRENT" "$BAK" && chmod 600 "$BAK" || fail "crontab 备份失败" 1
crontab "$NEW" || fail "crontab 安装失败" 1
crontab -l | grep -Fq "$MARKER" || fail "回读 crontab 未见 marker" 1
dupes="$(crontab -l | grep -cF -- "--project-root $PROJECT_ROOT")"
[ "$dupes" = 1 ] || fail "同一战线仍有 $dupes 条 tick 行（单派发者要求恰好 1 条）" 1
echo "CRONTAB_BACKUP $BAK"

# 4) 复算：装好的那一行现在能不能真跑通（此时 hermes 作业已不在，不会双档）
run="$(python3 "$TICK" --project-root "$PROJECT_ROOT" 2>&1 | tail -2)"
case "$run" in
    *ERROR*|*Traceback*) fail "首跑失败: $run" 1 ;;
esac
echo "FIRST_RUN $(printf '%s' "$run" | tr '\n' ' ')"
echo "TICK_CRON_OK slug=$SLUG mode=script marker='$MARKER'"
echo "复核口径: crontab -l | grep -F '$SLUG'; tail -5 $LOG_DIR/agent_loop_tick.cron.log"
echo "        hermes cron list --all（该战线作业应已不在）"
