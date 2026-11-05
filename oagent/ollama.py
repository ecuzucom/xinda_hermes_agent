"""Ollama HTTP 客户端：/api/chat（流式聚合 + 工具调用 + 重试），/api/tags、/api/ps、/api/version。

只用标准库 urllib（与 hermes_board 一致，保持仓库零第三方依赖）。

失败重试语义与看板归因对齐：每次失败尝试通过 on_attempt 回调上报
（attempt/max_attempts/retryable/will_retry/status/error_message），
由 agent 层落成 model.request.attempt_failed 事件。

重试判定、退避时长、异常归类、NDJSON 聚合都是纯函数，可脱离 socket 单测。
"""
from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.error
import urllib.request

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}
BACKOFF_S = [2.0, 5.0, 10.0]
DEFAULT_HOST = "http://127.0.0.1:11434"
GET_TIMEOUT_S = 10.0
ERROR_TEXT_CAP = 400


class ModelError(Exception):
    def __init__(self, message, status=None, retryable=False, error_type=None):
        super().__init__(message)
        self.message = message
        self.status = status
        self.retryable = retryable
        self.error_type = error_type


def model_error_type(status, text):
    """把 HTTP 状态 / 错误文本归一为稳定的看板 error_type。"""
    t = (text or "").lower()
    if status == 429 or "rate limit" in t or "too many" in t:
        return "quota_limited"
    if "timeout" in t or "timed out" in t:
        return "service_timeout"
    if status is not None and 500 <= int(status) < 600:
        return "model_unavailable"
    if "connection refused" in t or "reset" in t or "bad response format" in t:
        return "model_unavailable"
    return "model_unavailable"


# 可归类为「模型/网络失败」的异常：HTTP 状态错、连接与流错（OSError 已涵盖
# URLError / HTTPError / ConnectionError / socket.timeout）、响应格式错。
# 其它异常（TypeError 等编程错误）照旧向上抛，不被重试逻辑吞掉。
RETRY_ERRORS = (ModelError, OSError, http.client.HTTPException, ValueError, KeyError)


# ---- 纯决策函数（不碰 socket，单测直接调）----------------------------------
def is_retryable_status(status):
    """HTTP 状态码是否属于可重试类（408/429/5xx）。"""
    try:
        return int(status) in RETRYABLE_STATUS
    except (TypeError, ValueError):
        return False


def will_retry(retryable, attempt, max_attempts):
    """第 attempt 次失败后是否还要再试：仅可重试错误、且次数未用尽。"""
    return bool(retryable) and attempt < max_attempts


def backoff_delay(attempt):
    """第 attempt 次失败后的退避秒数（超出 BACKOFF_S 用末值封顶）。"""
    idx = min(max(int(attempt) - 1, 0), len(BACKOFF_S) - 1)
    return BACKOFF_S[idx]


def _error_body(exc, limit=ERROR_TEXT_CAP):
    """从 HTTP 错误响应体里取 Ollama 的 error 字段；取不到就退回原文前 limit 字符。"""
    try:
        raw = exc.read().decode("utf-8", "replace")
    except Exception:
        return f"http {getattr(exc, 'code', '?')}"
    if not raw:
        return f"http {getattr(exc, 'code', '?')}"
    try:
        body = json.loads(raw)
    except ValueError:
        return raw[:limit]
    if isinstance(body, dict) and body.get("error"):
        return str(body["error"])[:limit]
    return raw[:limit]


def http_error(exc):
    """把 urllib 的 HTTPError 翻成 ModelError（带状态码与可重试标记）。"""
    raise ModelError(_error_body(exc), status=exc.code,
                     retryable=is_retryable_status(exc.code)) from exc


def classify_failure(exc):
    """把异常归类成 (status, retryable, err_text)；重试决策只看这三元组。"""
    if isinstance(exc, ModelError):
        return exc.status, exc.retryable, exc.message
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code, is_retryable_status(exc.code), _error_body(exc)
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return None, True, f"timeout: {exc}"
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return None, True, f"timeout: {reason}"
        return None, True, f"connection refused/reset: {type(reason).__name__}"
    if isinstance(exc, http.client.HTTPException):
        return None, True, f"stream broken: {exc}"
    if isinstance(exc, (ConnectionError, OSError)):
        return None, True, f"connection refused/reset: {type(exc).__name__}"
    if isinstance(exc, (ValueError, KeyError)):
        return None, False, f"bad response format: {exc}"
    return None, False, f"{type(exc).__name__}: {exc}"


# ---- NDJSON 流聚合（纯函数）--------------------------------------------------
def parse_ndjson(stream):
    """生成器：把 NDJSON 流（任何按行可迭代的对象，如 HTTPResponse / BytesIO）解析成 dict。

    空行跳过；坏行抛 ValueError（json.JSONDecodeError），由上层归类为不可重试。
    """
    for raw in stream:
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", "replace")
        line = raw.strip()
        if not line:
            continue
        yield json.loads(line)


def aggregate_stream(chunks, model=None, on_delta=None):
    """把 chunk 序列聚合成 chat 响应：content 拼接、tool_calls 去重收集、终帧取统计。

    返回形状与非流式 /api/chat 一致：
      {message:{role,content,tool_calls?}, done, done_reason, prompt_eval_count,
       eval_count, total_duration, prompt_eval_duration, eval_duration, model}
    chunk 内 error → 模型侧错误（不可重试）；没有 done 终帧 → 流被截断（可重试）。
    """
    agg = {
        "message": {"role": "assistant", "content": ""},
        "done": False, "done_reason": None,
        "prompt_eval_count": 0, "eval_count": 0,
        "total_duration": None, "prompt_eval_duration": None, "eval_duration": None,
        "model": model,
    }
    tool_calls = []
    seen_tc = set()
    for chunk in chunks:
        if chunk.get("error"):
            raise ModelError(str(chunk["error"]), retryable=False)
        msg = chunk.get("message") or {}
        piece = msg.get("content") or ""
        if piece:
            agg["message"]["content"] += piece
            if on_delta:
                on_delta(piece)
        for tc in msg.get("tool_calls") or []:
            key = json.dumps(tc, sort_keys=True, ensure_ascii=False, default=str)
            if key not in seen_tc:
                seen_tc.add(key)
                tool_calls.append(tc)
        if chunk.get("done"):
            agg["done"] = True
            agg["done_reason"] = chunk.get("done_reason")
            for k in ("prompt_eval_count", "eval_count", "total_duration",
                      "prompt_eval_duration", "eval_duration", "load_duration"):
                if chunk.get(k) is not None:
                    agg[k] = chunk[k]
            if chunk.get("model"):
                agg["model"] = chunk["model"]
    if tool_calls:
        agg["message"]["tool_calls"] = tool_calls
        if not agg["done_reason"]:
            agg["done_reason"] = "tool_calls"
    if not agg["done"]:
        raise ModelError("stream ended without done frame", retryable=True)
    return agg


class Ollama:
    def __init__(self, host=DEFAULT_HOST, timeout=300.0):
        self.host = host.rstrip("/")
        self.timeout = timeout

    # ---- HTTP 基础 ---------------------------------------------------------
    def _open(self, path, payload=None, timeout=None):
        """发一次请求（payload 非空即 POST JSON），返回可按行读的 HTTPResponse。"""
        data = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.host + path, data=data, headers=headers,
                                     method="POST" if data is not None else "GET")
        return urllib.request.urlopen(
            req, timeout=self.timeout if timeout is None else timeout)

    # ---- 只读端点 ----------------------------------------------------------
    def _get(self, path, timeout=GET_TIMEOUT_S):
        try:
            with self._open(path, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as exc:
            http_error(exc)

    def tags(self):
        return self._get("/api/tags").get("models", [])

    def ps(self):
        return self._get("/api/ps").get("models", [])

    def version(self):
        return self._get("/api/version").get("version")

    # ---- chat --------------------------------------------------------------
    def chat(self, model, messages, tools=None, options=None, stream=True,
             keep_alive="30m", max_attempts=3, on_attempt=None, on_delta=None,
             timeout=None, deadline=None, clock=time.monotonic):
        """返回聚合后的响应 dict（含 attempts/wall_ms）。

        `timeout` 覆盖单次请求 socket 超时；`deadline` 为绝对 monotonic 截止时刻：
        每次连接前与每次退避 sleep 前都重算剩余预算，预算耗尽不再发起新调用，
        直接以 service_timeout 抛出，保证重试退避不会越过总 deadline。
        """
        payload = {
            "model": model,
            "messages": messages,
            "stream": bool(stream),
            "keep_alive": keep_alive,
        }
        if tools:
            payload["tools"] = tools
        if options:
            payload["options"] = options

        base_timeout = self.timeout if timeout is None else timeout
        last_err = None
        for attempt in range(1, max_attempts + 1):
            remaining = None if deadline is None else deadline - clock()
            if remaining is not None and remaining <= 0:
                raise ModelError(f"task deadline 用尽（请求前）", retryable=False,
                                 error_type="service_timeout")
            req_timeout = base_timeout if remaining is None else min(base_timeout, remaining)
            t0 = time.time()
            try:
                result = (self._chat_stream(payload, on_delta, req_timeout)
                          if stream else self._chat_once(payload, req_timeout))
                result["attempts"] = attempt
                result["wall_ms"] = round((time.time() - t0) * 1000, 1)
                return result
            except RETRY_ERRORS as exc:
                status, retryable, err_text = classify_failure(exc)
                last_err = (exc if isinstance(exc, ModelError)
                            else ModelError(err_text, status=status, retryable=retryable))
                last_err.error_type = model_error_type(status, err_text or last_err.message)

            retry = will_retry(retryable, attempt, max_attempts)
            if on_attempt:
                on_attempt({
                    "attempt": attempt, "max_attempts": max_attempts,
                    "status": status, "error_message": (err_text or "")[:500],
                    "error_type": last_err.error_type,
                    "retryable": retryable, "will_retry": retry,
                    "duration_ms": round((time.time() - t0) * 1000, 1),
                })
            if not retry:
                break
            delay = backoff_delay(attempt)
            if deadline is not None:
                left = deadline - clock()
                if left <= 0:
                    last_err.error_type = last_err.error_type or "service_timeout"
                    break
                delay = min(delay, left)
            time.sleep(delay)
        if last_err is not None and last_err.error_type is None:
            last_err.error_type = model_error_type(last_err.status, last_err.message)
        raise last_err or ModelError("unknown model failure", error_type="model_unavailable")

    def _chat_once(self, payload, timeout=None):
        """非流式：一次 POST，HTTP >=400 转 ModelError。"""
        try:
            with self._open("/api/chat", payload, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as exc:
            http_error(exc)

    def _chat_stream(self, payload, on_delta, timeout=None):
        """流式请求：按 NDJSON 行增量聚合，on_delta 每收到一片 content 就回调。"""
        try:
            with self._open("/api/chat", payload, timeout=timeout) as resp:
                return aggregate_stream(parse_ndjson(resp), model=payload.get("model"),
                                        on_delta=on_delta)
        except urllib.error.HTTPError as exc:
            http_error(exc)
