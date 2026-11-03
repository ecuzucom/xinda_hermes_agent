"""Agent 核心：agentic 循环（模型 ↔ 工具）、权限确认、上下文压缩、全程遥测。

一个 turn（用户一条指令）= 看板上的一个 task；一次模型请求、一次工具调用、
一次人工确认都会落成与 qoder-cn 同构的事件，被 agentboard 统一采集。
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime

from . import config, tools as tools_mod
from .ollama import ModelError
from .telemetry import Telemetry


class Agent:
    def __init__(self, session, ollama, model=None, mode=None, max_steps=None,
                 ctx=None, temperature=None, interactive=True, quiet=False,
                 echo_events=False):
        self.session = session
        self.ollama = ollama
        self.model = model or session.model or config.DEFAULT_MODEL
        self.mode = mode or session.mode or config.DEFAULT_MODE
        self.max_steps = int(max_steps or config.DEFAULT_MAX_STEPS)
        self.ctx = int(ctx or config.DEFAULT_CTX)
        self.temperature = float(temperature if temperature is not None
                                 else config.DEFAULT_TEMP)
        self.interactive = interactive and sys.stdin.isatty()
        self.quiet = quiet
        self.tel = Telemetry(session.events_path, echo=echo_events)
        self.req_counter = 0
        self.session_allow = set()   # 本次进程内用户选择「始终允许」的工具
        self.stats = {"in_tok": 0, "out_tok": 0, "model_req": 0, "model_fail": 0,
                      "tool_calls": 0, "tool_err": 0, "human_wait_ms": 0.0}
        self.sys_prompt = self._build_system_prompt()
        self._session_events_emitted = False

    # ---- 系统提示词 ----------------------------------------------------------
    def _build_system_prompt(self):
        env = (f"\n\n# 运行环境\n- 工作目录: {self.session.cwd}"
               f"\n- 日期: {datetime.now().strftime('%Y-%m-%d %H:%M')}"
               f"\n- 模型: {self.model}（本地 Ollama）"
               f"\n- 权限模式: {self.mode}")
        return config.SYSTEM_PROMPT + env + config.lessons_text()

    def _say(self, text="", end="\n"):
        if not self.quiet:
            print(text, end=end, flush=True)

    # ---- 会话级事件（每个进程发一次） ----------------------------------------
    def _emit_session_start(self):
        if self._session_events_emitted:
            return
        self._session_events_emitted = True
        self.tel.emit("session.config.loaded", {
            "project_root": self.session.cwd, "target_dir": self.session.cwd,
            "interactive": self.interactive, "model": self.model,
            "permission_mode": self.mode,
        })
        self.tel.emit("session.phase.finished", {
            "phase": "resume" if self.session.restored else "startup",
            "success": True, "cwd": self.session.cwd, "version": config.VERSION,
            "session_id": self.session.sid, "run_id": self.session.run_id,
        })

    def _next_request_id(self):
        self.req_counter += 1
        return f"{self.session.run_id}-r{self.req_counter}"

    # ---- 主循环 --------------------------------------------------------------
    def run_turn(self, user_text):
        """执行一个用户指令，返回 {status, answer, steps, ...}。"""
        self._emit_session_start()
        turn_id = self.session.next_turn_id()
        t_start = time.time()
        user_text = str(user_text or "").strip()

        self.tel.emit("turn.started", {
            "model": self.model, "prompt_length": len(user_text),
            "history_length": len(self.session.messages), "is_subagent": False,
        }, turn_id=turn_id)
        self.tel.emit("input.prompt.submitted", {
            "text_preview": user_text[:300], "text_length": len(user_text),
            "truncated": len(user_text) > 300, "is_subagent": False,
        }, turn_id=turn_id)

        self.session.append_message({"role": "user", "content": user_text})
        title = user_text.replace("\n", " ")[:80]
        self.session.save_meta(title=title if self.session.turn_count == 1 else None)

        step = 0
        empty_nudges = 0
        answer = None
        status = "failed"
        error = None
        last_prompt_tokens = 0

        try:
            while step < self.max_steps:
                step += 1
                loop_id = f"{turn_id}-s{step}"
                self.tel.emit("loop.iteration.started", {
                    "request_index": step, "model": self.model,
                }, turn_id=turn_id, loop_id=loop_id)

                request_id = self._next_request_id()
                history = self._history()
                self.tel.emit("model.request.started", {
                    "model": self.model, "request_index": step,
                    "tool_schema_count": len(tools_mod.TOOL_SCHEMAS),
                    "request_message_count": len(history),
                }, turn_id=turn_id, loop_id=loop_id, request_id=request_id)
                self.stats["model_req"] += 1

                try:
                    resp = self.ollama.chat(
                        self.model, history,
                        tools=tools_mod.TOOL_SCHEMAS,
                        options={"num_ctx": self.ctx, "temperature": self.temperature},
                        stream=True, keep_alive=config.KEEP_ALIVE,
                        max_attempts=config.MAX_ATTEMPTS,
                        on_attempt=lambda info: self._on_attempt_failed(
                            info, turn_id, loop_id, request_id),
                        on_delta=(lambda p: self._say(p, end="")) if not self.quiet else None,
                    )
                except ModelError as e:
                    self.stats["model_fail"] += 1
                    error = f"模型调用失败: {e.message}" + (f" (status={e.status})" if e.status else "")
                    self._say(f"\n[模型错误] {error}")
                    break

                msg = resp.get("message") or {}
                content = (msg.get("content") or "").strip()
                tcs = msg.get("tool_calls") or []
                stop_reason = resp.get("done_reason") or ("tool_calls" if tcs else "end_turn")
                in_tok = int(resp.get("prompt_eval_count") or 0)
                out_tok = int(resp.get("eval_count") or 0)
                last_prompt_tokens = in_tok or last_prompt_tokens
                self.stats["in_tok"] += in_tok
                self.stats["out_tok"] += out_tok
                if not self.quiet and content:
                    self._say()  # 流式输出后换行
                self.tel.emit("model.response.completed", {
                    "provider": "ollama", "model": resp.get("model") or self.model,
                    "stop_reason": stop_reason,
                    "input_tokens": in_tok, "output_tokens": out_tok,
                    "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
                    "total_duration": resp.get("total_duration"),
                    "eval_duration": resp.get("eval_duration"),
                    "prompt_eval_duration": resp.get("prompt_eval_duration"),
                    "attempts": resp.get("attempts"),
                }, turn_id=turn_id, loop_id=loop_id, request_id=request_id)

                if tcs:
                    assistant_msg = {"role": "assistant", "content": content}
                    assistant_msg["tool_calls"] = tcs
                    self.session.append_message(assistant_msg)
                    n_err = self._exec_tool_calls(tcs, turn_id, loop_id, step)
                    self.tel.emit("loop.iteration.finished", {
                        "reason": "tool_use", "request_index": step,
                        "tool_use_count": len(tcs), "tool_result_count": len(tcs),
                        "error_tool_result_count": n_err,
                    }, turn_id=turn_id, loop_id=loop_id)
                    if last_prompt_tokens > self.ctx * config.COMPACT_RATIO:
                        self._compact(last_prompt_tokens, turn_id)
                    continue

                if not content:
                    empty_nudges += 1
                    self.tel.emit("loop.iteration.finished", {
                        "reason": "empty_response", "request_index": step,
                        "tool_use_count": 0, "tool_result_count": 0,
                        "error_tool_result_count": 0,
                    }, turn_id=turn_id, loop_id=loop_id, level="warn")
                    if empty_nudges >= 2:
                        error = "empty_response: 模型连续返回空响应"
                        self._say(f"\n[异常] {error}")
                        break
                    self.session.append_message({
                        "role": "user",
                        "content": "[系统提示] 你上一条回复为空。请继续执行任务，或给出最终回答。"})
                    continue

                # 正常收尾
                answer = content
                self.session.append_message({"role": "assistant", "content": content})
                self.tel.emit("loop.iteration.finished", {
                    "reason": "end_turn", "request_index": step,
                    "tool_use_count": 0, "tool_result_count": 0,
                    "error_tool_result_count": 0,
                }, turn_id=turn_id, loop_id=loop_id)
                status = "success"
                break
            else:
                error = f"max_steps_exhausted: 达到最大步数 {self.max_steps} 仍未收敛"
                self._say(f"\n[异常] {error}")
                answer = answer or content or None

        except KeyboardInterrupt:
            status = "aborted"
            error = "user_abort: Ctrl+C"
            self._say("\n[中断] 用户终止本回合，会话已保存。")
        except Exception as e:
            status = "failed"
            error = f"{type(e).__name__}: {e}"
            self._say(f"\n[异常] {error}")

        reason = {"success": "end_turn", "failed": "error", "aborted": "abort"}[status]
        duration_ms = round((time.time() - t_start) * 1000, 1)
        self.tel.emit("turn.finished", {
            "reason": reason, "duration_ms": duration_ms, "num_turns": step,
            "input_tokens": self.stats["in_tok"], "output_tokens": self.stats["out_tok"],
            "error": error, "model": self.model,
        }, turn_id=turn_id)
        self.session.save_meta()

        return {
            "status": status, "answer": answer, "error": error, "steps": step,
            "turn_id": turn_id, "duration_ms": duration_ms,
            "in_tok": self.stats["in_tok"], "out_tok": self.stats["out_tok"],
            "tool_calls": self.stats["tool_calls"], "tool_err": self.stats["tool_err"],
            "model_req": self.stats["model_req"], "model_fail": self.stats["model_fail"],
            "session_id": self.session.sid,
        }

    def _on_attempt_failed(self, info, turn_id, loop_id, request_id):
        self.stats["model_fail"] += 1
        self.tel.emit("model.request.attempt_failed", {
            "status": info.get("status"), "error_message": info.get("error_message"),
            "error_name": "ModelError", "attempt": info.get("attempt"),
            "max_attempts": info.get("max_attempts"),
            "retryable": info.get("retryable"), "will_retry": info.get("will_retry"),
            "aborted": False, "duration_ms": info.get("duration_ms"),
        }, level="error", turn_id=turn_id, loop_id=loop_id, request_id=request_id)
        if not self.quiet:
            self._say(f"\n[重试 {info.get('attempt')}/{info.get('max_attempts')}] "
                      f"{(info.get('error_message') or '')[:160]}")

    # ---- 工具执行 --------------------------------------------------------------
    def _exec_tool_calls(self, tcs, turn_id, loop_id, step):
        n_err = 0
        for i, tc in enumerate(tcs):
            fn = tc.get("function") or {}
            name = fn.get("name") or "unknown"
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {"_raw": args}
            args = args if isinstance(args, dict) else {}
            tcid = tc.get("id") or f"tc-{turn_id}-{step}-{i}"

            self.tel.emit("tool.requested", {"tool_name": name, "args": args},
                          turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)
            self.stats["tool_calls"] += 1

            if name == "shell":
                self.tel.emit("tool.shell.started", {
                    "command": str(args.get("command") or "")[:2000],
                    "cwd": self.session.cwd, "shell_type": "bash",
                }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)

            # 权限
            allowed, output, is_err, exit_code, aborted = self._gate_and_run(
                name, args, tcid, turn_id, loop_id)

            if name == "shell" and allowed:
                self.tel.emit("tool.shell.finished", {
                    "exit_code": exit_code, "aborted": bool(aborted),
                    "output_length": len(output or ""),
                }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)

            status = "denied" if not allowed else ("error" if is_err else "success")
            self.tel.emit("tool.execution.finished", {
                "tool_name": name, "status": status, "content_type": "text",
                "text_chars": len(output or ""), "is_error": bool(is_err or not allowed),
            }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid,
                level="error" if (is_err or not allowed) else "info")
            if is_err or not allowed:
                self.stats["tool_err"] += 1
                n_err += 1

            self.session.append_message({"role": "tool", "content": output or "(无输出)"})
            if not self.quiet:
                mark = "✗" if (is_err or not allowed) else "✓"
                brief = tools_mod._brief(name, args).replace("\n", " ")[:110]
                self._say(f"  {mark} {name}: {brief}")
        return n_err

    def _gate_and_run(self, name, args, tcid, turn_id, loop_id):
        """权限判定 + 执行。返回 (allowed, output, is_err, exit_code, aborted)。"""
        handler = tools_mod.HANDLERS.get(name)
        if handler is None:
            return True, f"未知工具: {name}", True, None, 0

        if name in self.session_allow:
            decision, source, ask = "allow", "policy", ""
        else:
            decision, source, ask = tools_mod.decide(name, args, self.session.cwd, self.mode)

        if decision == "confirm":
            t_ask = time.time()
            self.tel.emit("permission.requested", {
                "tool_name": name, "args": args, "ask_message": ask[:400],
                "suggestions": [],
            }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)
            if not self.interactive:
                allowed = False
                wait_ms = 0.0
                behavior = "deny_noninteractive"
                src = "system"
                output = f"[权限拒绝] 非交互模式无法确认危险操作: {ask}"
            else:
                self._say(f"\n⚠ 需要确认 | {ask}")
                try:
                    ans = input("  执行? [y]是 / [n]否 / [a]本会话始终允许该工具 > ").strip().lower()
                except EOFError:
                    ans = "n"
                wait_ms = round((time.time() - t_ask) * 1000, 1)
                allowed = ans in ("y", "yes", "a", "always")
                if ans in ("a", "always"):
                    self.session_allow.add(name)
                behavior = "allow" if allowed else "deny"
                src = "user"
                output = None if allowed else f"[权限拒绝] 用户拒绝了该操作: {ask}"
            self.stats["human_wait_ms"] = max(self.stats["human_wait_ms"], wait_ms)
            self.tel.emit("permission.resolved", {
                "source": src, "allowed": allowed, "decision_behavior": behavior,
                "duration_ms": wait_ms,
            }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)
            if not allowed:
                return False, output, True, None, 0
        elif decision == "deny":
            self.tel.emit("permission.resolved", {
                "source": source or "policy", "allowed": False,
                "decision_behavior": "deny_policy", "duration_ms": 0,
            }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)
            return False, f"[权限拒绝] {ask}", True, None, 0
        elif source:
            self.tel.emit("permission.resolved", {
                "source": source, "allowed": True, "decision_behavior": "allow_policy",
                "duration_ms": 0,
            }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)

        ok, output, meta = handler(args, self.session.cwd)
        meta = meta or {}
        return True, output, not ok, meta.get("exit_code"), int(meta.get("aborted") or 0)

    # ---- 上下文 ----------------------------------------------------------------
    def _history(self):
        return [{"role": "system", "content": self.sys_prompt}] + self.session.messages

    def _compact(self, tokens_before, turn_id):
        """把较早的历史压缩成摘要，保留最近 COMPACT_KEEP 条消息。"""
        msgs = self.session.messages
        if len(msgs) <= config.COMPACT_KEEP + 2:
            return
        self.tel.emit("compression.progress", {
            "stage": "starting", "trigger": "token_budget",
            "tokens_before_compact": tokens_before,
        }, turn_id=turn_id)
        old = msgs[:-config.COMPACT_KEEP]
        blob = "\n".join(
            f"[{m.get('role')}] {str(m.get('content') or '')[:600]}" for m in old[-40:])
        try:
            resp = self.ollama.chat(
                self.model,
                [{"role": "system", "content": "你是会话摘要器。"},
                 {"role": "user", "content":
                     "把下面的 agent 工作历史压缩成要点摘要（中文，≤500字）：已完成的操作、"
                     "关键发现、当前任务状态、待办事项。只输出摘要本身。\n\n" + blob}],
                stream=False, options={"num_ctx": min(self.ctx, 8192),
                                       "temperature": 0.1},
                keep_alive=config.KEEP_ALIVE, max_attempts=1)
            summary = (resp.get("message") or {}).get("content") or "(摘要失败)"
        except Exception as e:
            summary = f"(摘要失败: {e})"
        self.session.messages = (
            [{"role": "user", "content": f"[历史上下文压缩摘要]\n{summary}"},
             {"role": "assistant", "content": "已了解历史上下文，继续当前任务。"}]
            + msgs[-config.COMPACT_KEEP:])
        self.tel.emit("compression.progress", {
            "stage": "done", "trigger": "token_budget",
            "tokens_before_compact": tokens_before,
        }, turn_id=turn_id)
        if not self.quiet:
            self._say(f"  [上下文压缩] {tokens_before} tokens → 摘要保留最近 "
                      f"{config.COMPACT_KEEP} 条消息")

    def close(self):
        self.tel.close()
