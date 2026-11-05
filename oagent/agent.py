"""Agent 核心：agentic 循环（模型 ↔ 工具）、权限确认、上下文压缩、全程遥测。

一个 turn（用户一条指令）= 看板上的一个 task。每回合创建独立的 `TurnStats` 与
`Deadline`，返回值与 `turn.finished` 使用同一份快照，二者口径必须一致；进程级
累计 `self.stats` 只用于 `/status`，绝不混入单回合指标。

九态收口（见 runtime.TASK_STATUSES）：显式写终态与 error_type，绝不把中断/超时/
拒绝停留在 running，也绝不因遥测写失败而伪造一个表面 success 的任务。
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime

from . import config, tools as tools_mod
from .ollama import ModelError
from .runtime import Deadline, TurnStats, TurnTimeout
from .telemetry import Telemetry, TelemetryError


class Agent:
    def __init__(self, session, ollama, model=None, mode=None, max_steps=None,
                 ctx=None, temperature=None, interactive=True, quiet=False,
                 echo_events=False, task_timeout_s=None, task_type=None,
                 prompt_profile=None, prompt_profile_text=""):
        self.session = session
        self.ollama = ollama
        self.model = model or session.model or config.DEFAULT_MODEL
        self.mode = mode or session.mode or config.DEFAULT_MODE
        self.max_steps = int(max_steps or config.DEFAULT_MAX_STEPS)
        self.ctx = int(ctx or config.DEFAULT_CTX)
        self.temperature = float(temperature if temperature is not None
                                 else config.DEFAULT_TEMP)
        self.interactive = bool(interactive) and sys.stdin.isatty()
        self.quiet = quiet
        self.task_timeout_s = float(task_timeout_s or config.DEFAULT_TASK_TIMEOUT_S)
        self.task_type = task_type or "general"
        self.prompt_profile = prompt_profile or "default"
        self.prompt_profile_text = prompt_profile_text or ""
        self.tel = Telemetry(session.events_path, echo=echo_events,
                             session_id=session.sid, run_id=session.run_id)
        self.req_counter = 0
        self.session_allow = set()
        # 进程级累计，仅供 /status；与每回合 TurnStats 分离。
        self.stats = {"in_tok": 0, "out_tok": 0, "model_req": 0, "model_fail": 0,
                      "tool_calls": 0, "tool_err": 0, "human_wait_ms": 0.0}
        self._cur = TurnStats()        # 当前回合计数
        self._deadline = None
        self._tool_fail = {}           # 本回合内 (tool,args) → 失败次数
        self._force_expired = False    # 测试接缝：强制本回合 deadline 到期
        self.sys_prompt = self._build_system_prompt()
        self._session_events_emitted = False

    # ---- 系统提示词 ----------------------------------------------------------
    def _build_system_prompt(self):
        env = (f"\n\n# 运行环境\n- 工作目录: {self.session.cwd}"
               f"\n- 日期: {datetime.now().strftime('%Y-%m-%d %H:%M')}"
               f"\n- 模型: {self.model}（本地 Ollama）"
               f"\n- 权限模式: {self.mode}")
        profile = (f"\n\n# 本任务策略画像（{self.prompt_profile}）\n"
                   + self.prompt_profile_text) if self.prompt_profile_text else ""
        return config.SYSTEM_PROMPT + env + profile + config.lessons_text()

    def _say(self, text="", end="\n"):
        if not self.quiet:
            print(text, end=end, flush=True)

    def _bump(self, field, n=1):
        setattr(self._cur, field, getattr(self._cur, field) + n)
        self.stats[field] = self.stats.get(field, 0) + n

    # ---- 会话/进程级事件（每个进程发一次） -----------------------------------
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
        # run 生命周期：崩溃时没有 run.finished，由看板 reconcile 收口。
        self.tel.emit("run.started", {
            "status": "running", "pid": os.getpid(),
            "started_at": time.time(), "session_id": self.session.sid,
        })

    def _next_request_id(self):
        self.req_counter += 1
        return f"{self.session.run_id}-r{self.req_counter}"

    # ---- 主循环 --------------------------------------------------------------
    def run_turn(self, user_text):
        """执行一个用户指令，返回与 turn.finished 一致的单回合快照 dict。"""
        turn_id = self.session.next_turn_id()
        cur = TurnStats()
        self._cur = cur
        deadline = Deadline(self.task_timeout_s)
        if self._force_expired:
            deadline.at = deadline.clock() - 1.0
        self._deadline = deadline
        self._tool_fail = {}
        t_start = time.time()
        user_text = str(user_text or "").strip()
        answer = None
        status = "failed"
        error = None
        error_type = None
        last_prompt_tokens = 0
        step = 0
        empty_nudges = 0

        try:
            self._emit_session_start()
            self.tel.emit("turn.started", {
                "model": self.model, "prompt_length": len(user_text),
                "history_length": len(self.session.messages), "is_subagent": False,
                "task_type": self.task_type, "prompt_profile": self.prompt_profile,
                "permission_mode": self.mode, "deadline_s": self.task_timeout_s,
            }, turn_id=turn_id)
            self.tel.emit("input.prompt.submitted", {
                "text_preview": user_text[:300], "text_length": len(user_text),
                "truncated": len(user_text) > 300, "is_subagent": False,
            }, turn_id=turn_id)

            self.session.append_message({"role": "user", "content": user_text})
            title = user_text.replace("\n", " ")[:80]
            self.session.save_meta(title=title if self.session.turn_count == 1 else None)

            while step < self.max_steps:
                deadline.check()
                step += 1
                loop_id = f"{turn_id}-s{step}"
                self.tel.emit("loop.iteration.started", {
                    "request_index": step, "model": self.model,
                }, turn_id=turn_id, loop_id=loop_id)
                self.tel.emit("run.heartbeat", {"pid": os.getpid()}, turn_id=turn_id)

                request_id = self._next_request_id()
                history = self._history()
                self.tel.emit("model.request.started", {
                    "model": self.model, "request_index": step,
                    "tool_schema_count": len(tools_mod.TOOL_SCHEMAS),
                    "request_message_count": len(history),
                }, turn_id=turn_id, loop_id=loop_id, request_id=request_id)
                self._bump("model_req")

                req_timeout = min(config.REQUEST_TIMEOUT_S, max(1.0, deadline.remaining_s()))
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
                        timeout=req_timeout, deadline=deadline.at,
                    )
                except ModelError as e:
                    self._bump("model_fail")
                    error_type = e.error_type or "model_unavailable"
                    if getattr(e, "status", None) == 429 or error_type == "quota_limited":
                        status, error_type = "quota_limited", "quota_limited"
                    elif error_type in ("service_timeout", "network_timeout"):
                        status, error_type = "timeout", error_type
                    else:
                        status = "failed"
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
                self._bump("in_tok", in_tok)
                self._bump("out_tok", out_tok)
                if not self.quiet and content:
                    self._say()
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
                    n_err, denial, waste = self._exec_tool_calls(tcs, turn_id, loop_id, step)
                    self.tel.emit("loop.iteration.finished", {
                        "reason": "tool_use", "request_index": step,
                        "tool_use_count": len(tcs), "tool_result_count": len(tcs),
                        "error_tool_result_count": n_err,
                    }, turn_id=turn_id, loop_id=loop_id)
                    if denial is not None:
                        status, error_type = "denied", denial
                        error = "任务因权限/用户拒绝而终止"
                        break
                    if waste:
                        status, error_type = "failed", "repeated_tool_waste"
                        error = "同一工具同一输入反复失败，判定为重复浪费并停止"
                        self._say(f"\n[异常] {error}")
                        break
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
                        error_type = "output_format_error"
                        error = "empty_response: 模型连续返回空响应"
                        self._say(f"\n[异常] {error}")
                        break
                    self.session.append_message({
                        "role": "user",
                        "content": "[系统提示] 你上一条回复为空。请继续执行任务，或给出最终回答。"})
                    continue

                answer = content
                self.session.append_message({"role": "assistant", "content": content})
                self.tel.emit("loop.iteration.finished", {
                    "reason": "end_turn", "request_index": step,
                    "tool_use_count": 0, "tool_result_count": 0,
                    "error_tool_result_count": 0,
                }, turn_id=turn_id, loop_id=loop_id)
                status, error_type, error = "success", None, None
                break
            else:
                status = "failed"
                error_type = "planning_nonconvergence"
                error = f"max_steps_exhausted: 达到最大步数 {self.max_steps} 仍未收敛"
                self._say(f"\n[异常] {error}")

        except TurnTimeout:
            status, error_type = "timeout", "service_timeout"
            error = f"task deadline {self.task_timeout_s}s 到期"
            self._say(f"\n[超时] {error}")
        except KeyboardInterrupt:
            status, error_type = "interrupted", None
            error = "user_abort: Ctrl+C"
            self._say("\n[中断] 用户终止本回合，会话已保存。")
        except TelemetryError as e:
            status, error_type = "failed", "telemetry_write_failed"
            error = f"遥测写入失败: {e}"
            print(f"[telemetry] {error}", file=sys.stderr)
        except Exception as e:
            status, error_type = "failed", self._exc_error_type(e)
            error = f"{type(e).__name__}: {e}"
            self._say(f"\n[异常] {error}")

        ended = time.time()
        duration_ms = round((ended - t_start) * 1000, 1)
        snapshot = cur.snapshot(
            status, run_id=self.session.run_id, turn_id=turn_id,
            started_at=t_start, ended_at=ended, duration_ms=duration_ms,
            steps=step, task_type=self.task_type, prompt_profile=self.prompt_profile,
            error_type=error_type, error=error,
            answer=(answer or "")[:2000] if answer else None,
            session_id=self.session.sid,
        )
        try:
            self.tel.emit("turn.finished", snapshot, turn_id=turn_id,
                          level="info" if status == "success" else "error")
        except TelemetryError as e:
            # 终态事件都写不下去，绝不能宣称成功
            snapshot["status"] = status = "failed"
            snapshot["error_type"] = error_type = "telemetry_write_failed"
            snapshot["error"] = error = f"turn.finished 落盘失败: {e}"
            print(f"[telemetry] {error}", file=sys.stderr)
        try:
            self.session.save_meta()
        except Exception:
            pass
        return snapshot

    @staticmethod
    def _exc_error_type(exc):
        s = str(exc).lower()
        if "context" in s or "token" in s:
            return "context_too_long"
        if "json" in s or "format" in s:
            return "output_format_error"
        if "permission" in s:
            return "permission_denied"
        return "internal_error"

    def _on_attempt_failed(self, info, turn_id, loop_id, request_id):
        self._bump("model_fail")
        self.tel.emit("model.request.attempt_failed", {
            "status": info.get("status"), "error_message": info.get("error_message"),
            "error_name": "ModelError", "error_type": info.get("error_type"),
            "attempt": info.get("attempt"),
            "max_attempts": info.get("max_attempts"),
            "retryable": info.get("retryable"), "will_retry": info.get("will_retry"),
            "aborted": False, "duration_ms": info.get("duration_ms"),
        }, level="error", turn_id=turn_id, loop_id=loop_id, request_id=request_id)
        if not self.quiet:
            self._say(f"\n[重试 {info.get('attempt')}/{info.get('max_attempts')}] "
                      f"{(info.get('error_message') or '')[:160]}")

    # ---- 工具执行 --------------------------------------------------------------
    def _exec_tool_calls(self, tcs, turn_id, loop_id, step):
        """返回 (error_count, denial_type, waste)。denial 非空即整回合终止为 denied。"""
        n_err = 0
        denial = None
        waste = False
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
            self._bump("tool_calls")

            if name == "shell":
                self.tel.emit("tool.shell.started", {
                    "command": str(args.get("command") or "")[:2000],
                    "cwd": self.session.cwd, "shell_type": "bash",
                }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)

            allowed, output, is_err, exit_code, aborted, denial_type = self._gate_and_run(
                name, args, tcid, turn_id, loop_id)

            if name == "shell" and allowed:
                self.tel.emit("tool.shell.finished", {
                    "exit_code": exit_code, "aborted": bool(aborted),
                    "output_length": len(output or ""),
                }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)

            status = "denied" if denial_type else ("error" if is_err else "success")
            self.tel.emit("tool.execution.finished", {
                "tool_name": name, "status": status, "content_type": "text",
                "text_chars": len(output or ""), "is_error": bool(is_err or denial_type),
            }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid,
                level="error" if (is_err or denial_type) else "info")

            if denial_type:
                denial = denial_type
                self._bump("tool_err")
                n_err += 1
                # 拒绝之后不再执行后续工具，也不追加结果给模型
                break

            self.session.append_message({"role": "tool", "content": output or "(无输出)"})
            if is_err:
                self._bump("tool_err")
                n_err += 1
                key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False, default=str))
                self._tool_fail[key] = self._tool_fail.get(key, 0) + 1
                if self._tool_fail[key] >= 3:
                    waste = True
            if not self.quiet:
                mark = "✗" if is_err else "✓"
                brief = tools_mod._brief(name, args).replace("\n", " ")[:110]
                self._say(f"  {mark} {name}: {brief}")
        return n_err, denial, waste

    def _gate_and_run(self, name, args, tcid, turn_id, loop_id):
        """权限判定 + 执行。返回 (allowed, output, is_err, exit_code, aborted, denial_type)。"""
        handler = tools_mod.HANDLERS.get(name)
        if handler is None:
            return True, f"未知工具: {name}", True, None, 0, None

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
                allowed, wait_ms = False, 0.0
                behavior, src = "deny_noninteractive", "system"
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
            self._cur.human_wait_ms = max(self._cur.human_wait_ms, wait_ms)
            self.stats["human_wait_ms"] = max(self.stats["human_wait_ms"], wait_ms)
            self.tel.emit("permission.resolved", {
                "source": src, "allowed": allowed, "decision_behavior": behavior,
                "duration_ms": wait_ms,
            }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)
            if not allowed:
                return False, output, True, None, 0, "user_denied"
        elif decision == "deny":
            self.tel.emit("permission.resolved", {
                "source": source or "policy", "allowed": False,
                "decision_behavior": "deny_policy", "duration_ms": 0,
            }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)
            return False, f"[权限拒绝] {ask}", True, None, 0, "permission_denied"
        elif source:
            self.tel.emit("permission.resolved", {
                "source": source, "allowed": True, "decision_behavior": "allow_policy",
                "duration_ms": 0,
            }, turn_id=turn_id, loop_id=loop_id, tool_call_id=tcid)

        # shell 超时受剩余预算约束，预算耗尽不再启动子进程
        if name == "shell" and self._deadline is not None:
            left = self._deadline.remaining_s()
            if left <= 0:
                raise TurnTimeout("task deadline 用尽（工具前）")
            args = dict(args)
            base = int(args.get("timeout") or tools_mod.SHELL_TIMEOUT_S)
            args["timeout"] = max(1, min(base, int(-(-left // 1))))

        ok, output, meta = handler(args, self.session.cwd)
        meta = meta or {}
        return True, output, not ok, meta.get("exit_code"), int(meta.get("aborted") or 0), None

    # ---- 上下文 ----------------------------------------------------------------
    def _history(self):
        return [{"role": "system", "content": self.sys_prompt}] + self.session.messages

    def _compact(self, tokens_before, turn_id):
        """把较早的历史压缩成摘要，保留最近 COMPACT_KEEP 条消息；完整转录不改写。"""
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
        compression_failed = False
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
            summary = (resp.get("message") or {}).get("content") or ""
            if not summary.strip():
                raise ValueError("empty summary")
        except Exception as e:
            compression_failed = True
            self.tel.emit("compression.failed", {
                "error_type": "compression_failed",
                "error": f"{type(e).__name__}: {e}",
                "trigger": "token_budget", "tokens_before_compact": tokens_before,
            }, turn_id=turn_id, level="error")
            # 确定性的截断摘要：摘要模型失败不删除完整转录，不阻断主循环
            summary = "\n".join(
                f"[{m.get('role')}] {str(m.get('content') or '')[:120]}" for m in old[-8:])
            summary = f"(确定性截断摘要，模型摘要失败)\n{summary}"[:1500]
        new_msgs = (
            [{"role": "user", "content": f"[历史上下文压缩摘要]\n{summary}"},
             {"role": "assistant", "content": "已了解历史上下文，继续当前任务。"}]
            + msgs[-config.COMPACT_KEEP:])
        self.session.replace_context(
            new_msgs, summary=summary, trigger="token_budget",
            tokens_before=tokens_before, turn_id=turn_id)
        self.tel.emit("compression.progress", {
            "stage": "failed" if compression_failed else "done", "trigger": "token_budget",
            "tokens_before_compact": tokens_before,
        }, turn_id=turn_id)
        if not self.quiet:
            self._say(f"  [上下文压缩] {tokens_before} tokens → 摘要保留最近 "
                      f"{config.COMPACT_KEEP} 条消息")

    def close(self):
        if self._session_events_emitted:
            try:
                self.tel.emit("run.finished", {
                    "status": "completed", "alive": 0, "pid": os.getpid(),
                    "ended_at": time.time(),
                })
            except TelemetryError:
                pass
        self.tel.close()
