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


def _banner(agent):
    s = agent.session
    print(f"oagent {config.VERSION} | 模型 {agent.model} | 模式 {agent.mode} | "
          f"ctx {agent.ctx} | 会话 {s.sid[:8]}")
    print(f"工作目录 {s.cwd} | 命令: /exit /status /model <名> /compact /new")


def cmd_chat(args):
    ollama, cfg = _ollama(args)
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
                  echo_events=args.events)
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
                  echo_events=args.events and not quiet)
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
    """任务后反思：让模型从会话轨迹提炼结构化经验，写入 lessons/candidates。"""
    ollama, cfg = _ollama(args)
    sid = args.session
    if not sid or sid == "last":
        rows = list_sessions(limit=1)
        if not rows:
            print("没有可反思的会话")
            return 1
        sid = rows[0]["session_id"]
    else:
        rows = [r for r in list_sessions(limit=100) if r["session_id"].startswith(sid)]
        if rows:
            sid = rows[0]["session_id"]
    sess_dir = os.path.join(config.SESSIONS_DIR, sid)
    msgs_path = os.path.join(sess_dir, "messages.jsonl")
    if not os.path.isfile(msgs_path):
        print(f"会话转录不存在: {sid}")
        return 1
    with open(msgs_path, encoding="utf-8") as fh:
        lines = fh.readlines()
    digest = []
    for line in lines[:200]:
        try:
            m = json.loads(line)
            content = str(m.get("content") or "").replace("\n", " ")[:400]
            tc = m.get("tool_calls")
            if tc:
                names = [t.get("function", {}).get("name") for t in tc]
                digest.append(f"[assistant→工具] {names} {content[:120]}")
            else:
                digest.append(f"[{m.get('role')}] {content}")
        except Exception:
            continue
    # 事件统计
    ev_stats = {"tool_err": 0, "model_fail": 0, "denied": 0, "turns": 0}
    for seg in glob.glob(os.path.join(config.LOGS_ROOT, "*", sid, "segments", "*.jsonl")):
        with open(seg, encoding="utf-8") as fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                t = e.get("type")
                if t == "tool.execution.finished":
                    d = e.get("data") or {}
                    if d.get("status") == "error":
                        ev_stats["tool_err"] += 1
                    elif d.get("status") == "denied":
                        ev_stats["denied"] += 1
                elif t == "model.request.attempt_failed":
                    ev_stats["model_fail"] += 1
                elif t == "turn.finished":
                    ev_stats["turns"] += 1

    prompt = (
        "你是 agent 执行经验提炼器。根据下面一次 oagent 会话的执行轨迹，"
        "提炼 1-5 条可复用经验教训。关注：失败与重试的原因、浪费的步骤、"
        "有效的策略、工具使用技巧、应固化的规则。\n"
        "只输出 JSON 数组，不要其他文字，格式：\n"
        '[{"category":"pitfall|best_practice|recommendation|process",'
        '"title":"一句话标题","body":"具体经验描述(中文,≤200字)","confidence":0.0到1.0}]\n\n'
        f"会话统计: {json.dumps(ev_stats, ensure_ascii=False)}\n\n"
        "执行轨迹:\n" + "\n".join(digest[-120:]))
    try:
        resp = ollama.chat(args.model or cfg["model"],
                           [{"role": "user", "content": prompt}],
                           stream=False, options={"temperature": 0.2, "num_ctx": 8192},
                           max_attempts=1)
        text = (resp.get("message") or {}).get("content") or ""
    except Exception as e:
        print(f"反思失败: {e}", file=sys.stderr)
        return 1
    m = __import__("re").search(r"\[[\s\S]*\]", text)
    if not m:
        print("模型未返回有效 JSON：", text[:300])
        return 1
    try:
        lessons = json.loads(m.group(0))
    except Exception as e:
        print(f"JSON 解析失败: {e}\n{text[:300]}")
        return 1
    os.makedirs(os.path.join(config.LESSONS_DIR, "candidates"), exist_ok=True)
    out_path = os.path.join(config.LESSONS_DIR, "candidates",
                            f"{time.strftime('%Y%m%d')}-{sid[:8]}.json")
    records = [{
        "category": l.get("category", "other"), "destination": "promoted.md",
        "title": l.get("title"), "body": l.get("body"),
        "confidence": l.get("confidence", 0.5),
        "evidence": [{"file": f"~/.oagent/sessions/{sid}/messages.jsonl", "lines": "全轨迹"}],
        "source": "oagent-reflect", "session_id": sid,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    } for l in lessons if isinstance(l, dict) and l.get("title")]
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(records, fh, ensure_ascii=False, indent=1)
    print(f"已提炼 {len(records)} 条经验 → {out_path}")
    for r in records:
        print(f"  [{r['category']}] {r['title']} (conf={r['confidence']})")
    print("提示: oagent lessons --promote <序号> 可固化到系统提示词")
    return 0


def cmd_lessons(args):
    cand_dir = os.path.join(config.LESSONS_DIR, "candidates")
    files = sorted(glob.glob(os.path.join(cand_dir, "*.json")))
    all_c = []
    for fp in files:
        try:
            with open(fp, encoding="utf-8") as fh:
                data = json.load(fh)
            for item in (data if isinstance(data, list) else [data]):
                item["_file"] = os.path.basename(fp)
                all_c.append(item)
        except Exception:
            continue
    if args.promote:
        idx = args.promote - 1
        if idx < 0 or idx >= len(all_c):
            print(f"序号超出范围（共 {len(all_c)} 条候选）")
            return 1
        item = all_c[idx]
        os.makedirs(config.LESSONS_DIR, exist_ok=True)
        with open(config.PROMOTED_LESSONS, "a", encoding="utf-8") as fh:
            fh.write(f"\n- [{item.get('category')}] {item.get('title')}: "
                     f"{item.get('body')}\n")
        print(f"已固化到 {config.PROMOTED_LESSONS}: {item.get('title')}")
        return 0
    print(f"== 候选经验（{len(all_c)} 条，来自 oagent reflect）==")
    for i, item in enumerate(all_c, 1):
        print(f" {i:>3}. [{item.get('category')}] {item.get('title')} "
              f"(conf={item.get('confidence')}) <{item.get('_file')}>")
        if args.verbose:
            print(f"      {item.get('body')}")
    if os.path.isfile(config.PROMOTED_LESSONS):
        with open(config.PROMOTED_LESSONS, encoding="utf-8") as fh:
            text = fh.read().strip()
        print(f"\n== 已固化经验（注入系统提示词）==\n{text}")
    else:
        print("\n(尚无已固化经验)")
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

    rf = sub.add_parser("reflect", help="会话反思：提炼结构化经验到 lessons/candidates")
    rf.add_argument("--session", default="last", help="会话 ID，默认最近一次")
    rf.add_argument("-m", "--model", help="反思所用模型")
    rf.set_defaults(func=cmd_reflect)

    ls = sub.add_parser("lessons", help="查看/固化经验")
    ls.add_argument("--promote", type=int, metavar="N", help="把第 N 条候选固化进系统提示词")
    ls.add_argument("-v", "--verbose", action="store_true")
    ls.set_defaults(func=cmd_lessons)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    rc = args.func(args)
    sys.exit(rc or 0)


if __name__ == "__main__":
    main()
