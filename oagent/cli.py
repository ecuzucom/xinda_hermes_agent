"""oagent 命令行入口：chat / run / sessions / models / reflect / lessons。

退出码约定：成功 0，失败 1（argparse 自身的用法错误仍为 2）。
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time

from . import config
from .agent import Agent
from .ollama import Ollama
from .session import Session, list_sessions


def _ollama(args):
    cfg = config.load_user_config()
    host = getattr(args, "host", None) or cfg["host"]
    return Ollama(host=host, timeout=config.REQUEST_TIMEOUT_S), cfg


def _turn_kwargs(args, cfg):
    """从命令行与配置解析任务画像、总 deadline、提示词 profile。

    未知 prompt_profile 硬失败（不静默回退 default），返回 (kwargs, err)；
    err 非空时调用方应报错退出。
    """
    profile = getattr(args, "prompt_profile", None) or "default"
    try:
        text = config.prompt_profile_text(profile, cfg["prompt_profiles"])
    except ValueError as e:
        return None, str(e)
    timeout = getattr(args, "timeout_sec", None) or cfg["task_timeout"]
    return {
        "task_timeout_s": float(timeout),
        "task_type": getattr(args, "task_type", None) or "general",
        "prompt_profile": profile,
        "prompt_profile_text": text,
    }, None


def _banner(agent):
    s = agent.session
    print(f"oagent {config.VERSION} | 模型 {agent.model} | 模式 {agent.mode} | "
          f"ctx {agent.ctx} | 会话 {s.sid[:8]}")
    print(f"工作目录 {s.cwd} | 命令: /exit /status /model <名> /compact /new")


def cmd_chat(args):
    ollama, cfg = _ollama(args)
    turn_kwargs, err = _turn_kwargs(args, cfg)
    if err:
        print(f"错误: {err}", file=sys.stderr)
        return 1
    model = args.model or cfg["model"]
    mode = "auto" if args.yolo else (args.mode or cfg["mode"])
    if args.resume:
        sess = Session.resume(args.resume, model=model, mode=mode)
    else:
        sess = Session.create(os.getcwd(), model, mode)
    agent = Agent(sess, ollama, model=model, mode=mode,
                  max_steps=args.max_steps or cfg["max_steps"],
                  ctx=args.ctx or cfg["ctx"],
                  temperature=args.temp if args.temp is not None else cfg["temperature"],
                  echo_events=args.events, **turn_kwargs)
    _banner(agent)
    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        if text in ("/exit", "/quit", "/q"):
            break
        if text == "/status":
            print(json.dumps({"session": sess.sid, "model": agent.model,
                              "mode": agent.mode, "turns": sess.turn_count,
                              "stats": agent.stats}, ensure_ascii=False, indent=1))
            continue
        if text.startswith("/model"):
            parts = text.split(maxsplit=1)
            if len(parts) > 1:
                agent.model = parts[1].strip()
                sess.model = agent.model
                print(f"模型已切换: {agent.model}")
            else:
                print(f"当前模型: {agent.model}")
            continue
        if text == "/compact":
            agent._compact(0, f"t{sess.turn_count}")
            continue
        if text == "/new":
            sess = Session.create(os.getcwd(), agent.model, agent.mode)
            agent.session = sess
            agent.tel.close()
            from .telemetry import Telemetry
            agent.tel = Telemetry(sess.events_path, echo=args.events)
            agent._session_events_emitted = False
            print(f"新会话: {sess.sid[:8]}")
            continue
        result = agent.run_turn(text)
        if result["status"] != "success":
            print(f"\n[任务状态] {result['status']}: {result.get('error') or ''}")
        print(f"── {result['steps']} 步 | {result['tool_calls']} 次工具 | "
              f"{result['in_tok']}+{result['out_tok']} tok | "
              f"{result['duration_ms']/1000:.1f}s")
    agent.close()
    sess.save_meta()
    print(f"会话已保存: {sess.sid}")


def cmd_run(args):
    ollama, cfg = _ollama(args)
    turn_kwargs, err = _turn_kwargs(args, cfg)
    if err:
        print(f"错误: {err}", file=sys.stderr)
        return 1
    model = args.model or cfg["model"]
    mode = "auto" if args.yolo else (args.mode or cfg["mode"])
    task = args.task
    if args.file:
        with open(args.file, "r", encoding="utf-8") as fh:
            task = fh.read()
    if not task:
        print("错误: 缺少任务描述（位置参数或 -f 文件）", file=sys.stderr)
        return 1
    cwd = args.cwd or os.getcwd()
    if args.session:
        sess = Session.resume(args.session, model=model, mode=mode)
    else:
        sess = Session.create(cwd, model, mode)
    quiet = bool(args.json)
    agent = Agent(sess, ollama, model=model, mode=mode,
                  max_steps=args.max_steps or cfg["max_steps"],
                  ctx=args.ctx or cfg["ctx"],
                  temperature=args.temp if args.temp is not None else cfg["temperature"],
                  interactive=not args.non_interactive, quiet=quiet,
                  echo_events=args.events and not quiet, **turn_kwargs)
    if not quiet:
        print(f"[oagent] 会话 {sess.sid[:8]} | 模型 {model} | 模式 {mode}")
        print(f"[oagent] 任务: {task[:200]}")
    result = agent.run_turn(task)
    agent.close()
    sess.save_meta()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        if result.get("answer"):
            print(f"\n{result['answer']}")
        print(f"\n[结果] {result['status']} | {result['steps']} 步 | "
              f"工具 {result['tool_calls']} 次(错 {result['tool_err']}) | "
              f"模型 {result['model_req']} 次(败 {result['model_fail']}) | "
              f"tok {result['in_tok']}+{result['out_tok']} | "
              f"{result['duration_ms']/1000:.1f}s | 会话 {result['session_id'][:8]}")
    return 0 if result["status"] == "success" else 1


def cmd_sessions(args):
    if args.sid:
        sess_dir = os.path.join(config.SESSIONS_DIR, args.sid)
        if not os.path.isdir(sess_dir):
            matches = glob.glob(os.path.join(config.SESSIONS_DIR, f"{args.sid}*"))
            if not matches:
                print(f"会话不存在: {args.sid}")
                return 1
            sess_dir = matches[0]
        meta_path = os.path.join(sess_dir, "meta.json")
        meta = json.load(open(meta_path, encoding="utf-8")) if os.path.isfile(meta_path) else {}
        print(json.dumps(meta, ensure_ascii=False, indent=1))
        msgs_path = os.path.join(sess_dir, "messages.jsonl")
        if args.tail and os.path.isfile(msgs_path):
            with open(msgs_path, encoding="utf-8") as fh:
                lines = fh.readlines()
            for line in lines[-args.tail:]:
                try:
                    m = json.loads(line)
                    role = m.get("role")
                    content = str(m.get("content") or "")[:300]
                    tc = m.get("tool_calls")
                    print(f"[{role}] {content}" + (f" | tool_calls={len(tc)}" if tc else ""))
                except Exception:
                    pass
        return 0
    rows = list_sessions(limit=args.limit)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    if not rows:
        print("(暂无会话)")
        return 0
    print(f"{'会话ID':<38} {'回合':>4} {'消息':>5}  {'模型':<22} 最近更新")
    for r in rows:
        ts = time.strftime("%m-%d %H:%M", time.localtime(r["updated_at"]))
        print(f"{r['session_id']:<38} {r['turns']:>4} {r['messages']:>5}  "
              f"{(r['model'] or '-'):<22} {ts}  {r['title'][:40]}")
    return 0


def cmd_models(args):
    ollama, _ = _ollama(args)
    try:
        tags = ollama.tags()
        loaded = {m["name"]: m for m in ollama.ps()}
    except Exception as e:
        print(f"无法连接 Ollama ({ollama.host}): {e}", file=sys.stderr)
        return 1
    print(f"Ollama {ollama.host}")
    for m in tags:
        size_gb = (m.get("size") or 0) / 1e9
        d = m.get("details") or {}
        mark = "● 已加载" if m["name"] in loaded else "○"
        extra = ""
        if m["name"] in loaded:
            lm = loaded[m["name"]]
            extra = f" | ctx={lm.get('size_ctx') or '-'} vram={round((lm.get('size_vram') or 0)/1e9,1)}GB"
        print(f" {mark} {m['name']:<28} {size_gb:5.1f}GB  "
              f"{d.get('family') or '-'} {d.get('parameter_size') or ''} "
              f"{d.get('quantization_level') or ''}{extra}")
    return 0


def cmd_reflect(args):
    """任务后反思：先采集+分析 oagent 自己的遥测，再把派生证据交给模型提炼经验。

    组合根纪律：`hermes_board.reflection` 不反向依赖 ollama，chat_fn 由这里注入；
    产物一律以 source=model_reflection 的 candidate 落 SQLite，等人工 approve 才进提示词。
    """
    from hermes_board import reflection
    from hermes_board.ingest import run_ingest
    from hermes_board.report import refresh
    from hermes_board.store import DEFAULT_DB, connect, fetch_one, init_db

    ollama, cfg = _ollama(args)
    model = args.model or cfg["model"]

    def chat_fn(prompt):
        try:
            resp = ollama.chat(model, [{"role": "user", "content": prompt}],
                               stream=False,
                               options={"temperature": 0.2, "num_ctx": 8192},
                               max_attempts=1)
        except Exception as e:  # noqa: BLE001 - 模型不可达只反馈失败，不伪造经验
            print(f"反思模型调用失败: {e}", file=sys.stderr)
            return ""
        return (resp.get("message") or {}).get("content") or ""

    db = args.db or str(DEFAULT_DB)
    conn = connect(db)
    init_db(conn)
    run_ingest(conn, clis=["oagent"])
    refresh(conn)

    sid = args.session
    if not sid or sid == "last":
        row = fetch_one(conn, "SELECT session_id FROM tasks WHERE cli='oagent' "
                              "AND session_id IS NOT NULL AND session_id<>'' "
                              "ORDER BY started_at DESC LIMIT 1")
        sid = row["session_id"] if row else None
    wrote = reflection.reflect(conn, chat_fn, session_id=sid)
    conn.close()
    if not wrote:
        print("没有生成新的经验候选（模型未按合同返回或无可反思任务）")
        return 1
    print(f"已提炼 {len(wrote)} 条经验候选 → {db} (status=candidate)")
    for r in wrote:
        print(f"  [{r['kind']}] {r['pattern']} (conf={r['confidence']}) <{r['lesson_id']}>")
    print("提示: oagent lessons --approve <lesson_id> 固化进系统提示词")
    return 0


def _migrate_legacy_candidates(conn):
    """把旧版 `lessons/candidates/*.json` 只读迁移进 SQLite（按内容指纹去重，不回写旧文件）。"""
    from hermes_board.lessons import add_legacy_candidate

    cand_dir = os.path.join(config.LESSONS_DIR, "candidates")
    n = 0
    for fp in sorted(glob.glob(os.path.join(cand_dir, "*.json"))):
        try:
            with open(fp, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:  # noqa: BLE001 - 坏文件跳过，不拖垮整轮
            continue
        for item in (data if isinstance(data, list) else [data]):
            if isinstance(item, dict) and add_legacy_candidate(conn, item):
                n += 1
    conn.commit()
    return n


def cmd_lessons(args):
    """查看/审批经验：统一读 SQLite，旧 JSON 只读迁移，approve/reject 重建 promoted.md。"""
    from hermes_board import reflection
    from hermes_board.store import DEFAULT_DB, connect, fetch_all, init_db

    db = args.db or str(DEFAULT_DB)
    conn = connect(db)
    init_db(conn)
    _migrate_legacy_candidates(conn)

    if args.approve or args.reject:
        lesson_id = args.approve or args.reject
        status = "approved" if args.approve else "rejected"
        try:
            reflection.review_lesson(conn, lesson_id, status)
        except KeyError:
            print(f"经验不存在: {lesson_id}", file=sys.stderr)
            conn.close()
            return 1
        # 从 approved 行原子重建 promoted.md：去重、受 cap 约束、rejected 不进
        config.write_promoted(reflection.promoted_markdown(conn))
        verb = "批准" if status == "approved" else "否决"
        print(f"已{verb}: {lesson_id} → promoted.md 已重建")
        conn.close()
        return 0

    if args.status:
        rows = fetch_all(conn, "SELECT * FROM lessons WHERE status=? "
                               "ORDER BY confidence DESC, created_at", (args.status,))
    else:
        rows = fetch_all(conn, "SELECT * FROM lessons "
                               "ORDER BY status, confidence DESC, created_at")
    print(f"== 经验（{len(rows)} 条，来自 SQLite lessons）==")
    for r in rows:
        print(f" {r['lesson_id']} [{r['status']}] ({r['confidence']}) "
              f"{r['kind']}: {r['title'] or r['pattern']}")
        if args.verbose and r.get("body"):
            print(f"      {r['body']}")
    promoted = reflection.promoted_markdown(conn)
    if promoted:
        print(f"\n== 已批准经验（注入系统提示词）==\n{promoted}")
    else:
        print("\n(尚无已批准经验)")
    conn.close()
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog="oagent",
        description="本地 Ollama 驱动的 agent CLI：会话 + 任务执行 + 全程遥测（供 agentboard 看板采集）")
    p.add_argument("--version", action="version", version=f"oagent {config.VERSION}")
    p.add_argument("--host", help=f"Ollama 地址，默认 {config.OLLAMA_HOST}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_common(sp):
        sp.add_argument("-m", "--model", help="模型名（默认取 ~/.oagent/config.json 或 "
                                              f"{config.DEFAULT_MODEL}）")
        sp.add_argument("--mode", choices=list(config.MODES), help="权限模式：ask/auto/plan")
        sp.add_argument("--yolo", action="store_true", help="等价 --mode auto")
        sp.add_argument("--max-steps", type=int, help="单回合最大工具循环步数")
        sp.add_argument("--ctx", type=int, help="模型上下文窗口 num_ctx")
        sp.add_argument("--temp", type=float, help="采样温度")
        sp.add_argument("--timeout-sec", dest="timeout_sec", type=float,
                        help="本回合总 deadline（秒），默认 1800，可用 OAGENT_TASK_TIMEOUT 覆盖")
        sp.add_argument("--task-type", dest="task_type",
                        help="任务规范化画像（默认 general）")
        sp.add_argument("--prompt-profile", dest="prompt_profile",
                        help="config.json prompt_profiles 里的命名策略（未知则硬失败）")
        sp.add_argument("--events", action="store_true", help="stderr 回显遥测事件（调试）")

    c = sub.add_parser("chat", help="交互式会话")
    add_common(c)
    c.add_argument("-r", "--resume", help="恢复指定会话（ID 前缀即可）")
    c.set_defaults(func=cmd_chat)

    r = sub.add_parser("run", help="一次性任务执行（headless，可 --json 供脚本/hermes 调度）")
    r.add_argument("task", nargs="?", help="任务描述")
    add_common(r)
    r.add_argument("-f", "--file", help="从文件读取任务描述")
    r.add_argument("-s", "--session", help="在既有会话上继续执行")
    r.add_argument("--cwd", help="任务工作目录（默认当前目录）")
    r.add_argument("--json", action="store_true", help="只输出结构化结果 JSON")
    r.add_argument("--non-interactive", action="store_true",
                   help="无 TTY 场景：需要确认的操作一律拒绝")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("sessions", help="会话列表 / 详情")
    s.add_argument("sid", nargs="?", help="会话 ID（前缀匹配）")
    s.add_argument("--tail", type=int, default=0, help="显示转录最后 N 条消息")
    s.add_argument("--limit", type=int, default=30)
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_sessions)

    mo = sub.add_parser("models", help="列出 Ollama 模型与加载状态")
    mo.set_defaults(func=cmd_models)

    rf = sub.add_parser("reflect", help="会话反思：提炼结构化经验到 SQLite lessons（candidate）")
    rf.add_argument("--session", default="last", help="会话 ID，默认最近一次")
    rf.add_argument("-m", "--model", help="反思所用模型")
    rf.add_argument("--db", default=None, help="看板 SQLite 路径（默认 hermes_board 库）")
    rf.set_defaults(func=cmd_reflect)

    ls = sub.add_parser("lessons", help="查看/审批经验（SQLite lessons + promoted.md）")
    ls.add_argument("--db", default=None, help="看板 SQLite 路径（默认 hermes_board 库）")
    ls.add_argument("--status", choices=["candidate", "approved", "rejected"],
                    help="按状态过滤列表")
    ls.add_argument("--approve", metavar="LESSON_ID", help="批准指定经验并重建 promoted.md")
    ls.add_argument("--reject", metavar="LESSON_ID", help="否决指定经验（不进提示词）")
    ls.add_argument("-v", "--verbose", action="store_true")
    ls.set_defaults(func=cmd_lessons)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    rc = args.func(args)
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
