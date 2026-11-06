"""本地只读 Web 看板：http.server + 展示层单文件前端（hermes_board/web.py），无任何写操作路由。

安全边界（Task 9 收紧为「真只读」）：
- 只绑 127.0.0.1；只暴露 GET，POST/PUT/PATCH/DELETE 一律 405；
- 每个请求都用 `store.connect_readonly`（SQLite mode=ro）打开既有库：既拒写、也不
  会在库缺失时顺手建一个空库掩盖采集失败；
- 响应全部来自看板库（已脱敏摘要，无原文），异常响应只回错误类型名，不泄露路径或 SQL；
- 所有区块共用 Task 7 的 filters 口径（`/api/filters` 暴露可选项，`/api/summary`、
  `/api/tasks`、`/api/anomalies` 消费同一套筛选键），杜绝「同一指标两处口径不一致」；
- 例外一处：`/api/kanban` 不读中枢库，它按 `kanban` 模块的只读口径直读 hermes 看板库
  （`mode=ro`，另一套状态机），因此不受上面那条 filters 口径约束。
"""
from __future__ import annotations

import json
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import errors, kanban, states
from .filters import clean_filters, task_rows
from .kpi import daily_trend, kpi
from .report import build_summary
from .store import DEFAULT_DB, connect_readonly, fetch_all, fetch_one
from .web import INDEX_HTML, LABELS as WEB_LABELS


def _json(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")


def _filters(qs: dict) -> dict:
    return clean_filters(qs)


def _available(conn, sql: str, params=()) -> list[str]:
    """distinct 取值列表（供筛选下拉），过滤掉空值。"""
    return sorted({r[list(r.keys())[0]] for r in fetch_all(conn, sql, params)
                   if r[list(r.keys())[0]]})


def make_handler(db_path: Path):
    class Handler(BaseHTTPRequestHandler):
        # HTTP/1.1 + keep-alive：默认 HTTP/1.0 每条响应都断一次连接，看板首屏要
        # 连发 filters/summary/tasks 四个请求，复用连接明显更省往返。每条响应都带
        # Content-Length，所以复用是安全的；只读语义与此无关——仍然是只 GET、
        # 写方法 405、每请求 mode=ro 开库。
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # 安静模式
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _readonly(self):
            """每个请求都开一条 mode=ro 连接：库缺失或不可读只回笼统错误，不外泄路径。"""
            try:
                return connect_readonly(db_path)
            except (sqlite3.Error, OSError):
                self._send(503, _json({"error": "database unavailable"}), "application/json")
                return None

        def _reject_write(self):
            # 只读观察层：任何写方法一律 405，不提供「执行/修改/删除」入口。
            # keep-alive 下必须先把请求体吞掉再回话：残留字节会被同一条连接的
            # 下一个请求当成请求行，表现为「界面刷新一次正常、第二次随机挂住」。
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self._send(405, _json({"error": "method not allowed"}), "application/json")

        do_POST = do_PUT = do_PATCH = do_DELETE = lambda self: self._reject_write()  # noqa: E731

        def do_GET(self):  # noqa: N802 - http.server 约定
            parsed = urlparse(self.path)
            qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            conn = self._readonly()
            if conn is None:
                return
            try:
                self._route(conn, parsed.path, qs)
            except Exception as exc:  # noqa: BLE001 - 只回类型名，不泄露 SQL/路径
                self._send(500, _json({"error": type(exc).__name__}), "application/json")
            finally:
                conn.close()

        def _route(self, conn, path: str, qs: dict):
            if path == "/":
                self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/filters":
                models = set(_available(conn, "SELECT DISTINCT model FROM tasks WHERE model<>''"))
                models |= set(_available(conn, "SELECT DISTINCT model FROM model_calls WHERE model<>''"))
                self._send(200, _json({
                    "cli": _available(conn, "SELECT DISTINCT cli FROM tasks WHERE cli<>''"),
                    "status": list(errors.TASK_STATUSES),
                    "model": sorted(m for m in models if m),
                    "tool": _available(conn,
                                       "SELECT DISTINCT tool_name FROM tool_calls WHERE tool_name<>''"),
                    "task_type": _available(conn,
                                            "SELECT DISTINCT task_type FROM tasks WHERE task_type<>''"),
                    "prompt_profile": _available(conn,
                                                 "SELECT DISTINCT prompt_profile FROM tasks WHERE prompt_profile<>''"),
                    "project": _available(conn,
                                          "SELECT DISTINCT project FROM tasks WHERE project<>''"),
                    # 展示标签随可选项一起下发：中文名只有 errors.py 一份真源。前端硬编码
                    # 第二份映射，就会让 CLI 与 Web 对同一个 error_type 说两种话（HC-02 同族）。
                    "labels": {
                        "status": dict(errors.STATUS_LABEL),
                        "kind": dict(errors.KIND_LABEL),
                        "kind_category": dict(errors.KIND_CATEGORY),
                        **WEB_LABELS,
                    },
                }), "application/json")
                return
            if path == "/api/summary":
                filters = _filters(qs)
                summary = build_summary(conn, filters)
                summary["anomalies"] = states.anomalies(conn, filters, limit=10)
                self._send(200, _json(summary), "application/json")
                return
            if path == "/api/anomalies":
                self._send(200, _json(states.anomalies(conn, _filters(qs),
                                                       limit=min(int(qs.get("limit", 20)), 100))),
                           "application/json")
                return
            if path == "/api/tasks":
                limit = min(int(qs.get("limit", 100)), 500)
                self._send(200, _json(task_rows(conn, _filters(qs), limit)), "application/json")
                return
            if path == "/api/task":
                tid = qs.get("id", "")
                task = fetch_one(conn, "SELECT * FROM tasks WHERE task_id=?", (tid,))
                if not task:
                    self._send(404, _json({"error": "task not found"}), "application/json")
                    return
                self._send(200, _json({
                    "task": task,
                    "tool_calls": fetch_all(
                        conn, "SELECT * FROM tool_calls WHERE task_id=? ORDER BY ts, call_id", (tid,)),
                    "model_calls": fetch_all(
                        conn, "SELECT * FROM model_calls WHERE task_id=? ORDER BY ts, call_id", (tid,)),
                    "events": fetch_all(
                        conn, "SELECT * FROM events WHERE task_id=? ORDER BY ts, event_key", (tid,)),
                }), "application/json")
                return
            if path == "/api/session":
                key = qs.get("key", "")
                sess = fetch_all(conn, "SELECT * FROM sessions WHERE session_key=?", (key,))
                tasks = fetch_all(conn, "SELECT * FROM tasks WHERE session_key=? ORDER BY seq", (key,))
                tools = fetch_all(conn, "SELECT * FROM tool_calls WHERE session_key=? ORDER BY ts LIMIT 50", (key,))
                models = fetch_all(conn, "SELECT * FROM model_calls WHERE session_key=? ORDER BY ts LIMIT 50", (key,))
                self._send(200, _json({"session": sess[0] if sess else None,
                                       "tasks": tasks, "tools": tools, "models": models}),
                           "application/json")
                return
            if path == "/api/cli_usage":
                self._send(200, _json(kpi(conn, _filters(qs))["cli_usage"]), "application/json")
                return
            if path == "/api/issues":
                self._send(200, _json(fetch_all(
                    conn, "SELECT * FROM issues ORDER BY occurrences DESC LIMIT 100")),
                    "application/json")
                return
            if path == "/api/lessons":
                self._send(200, _json(fetch_all(
                    conn, "SELECT * FROM lessons ORDER BY confidence DESC LIMIT 100")),
                    "application/json")
                return
            if path == "/api/trend":
                self._send(200, _json(daily_trend(conn, int(qs.get("days", 14)), _filters(qs))),
                           "application/json")
                return
            if path == "/api/kanban":
                # 统筹卡分派与执行进度：读 hermes 看板库，与中枢库无关
                self._send(200, _json(kanban.snapshot_all(
                    stall_minutes=max(int(qs.get("stall-minutes", 5)), 1),
                    hours=max(float(qs.get("hours", 0)), 0),
                    slug=qs.get("board", ""))), "application/json")
                return
            self._send(404, _json({"error": "not found"}), "application/json")

    return Handler


def serve(db_path: Path | str | None = None, host: str = "127.0.0.1", port: int = 8788) -> None:
    """启动只读看板服务。**不创建缺失库**：先用只读连接验证库存在，缺失即抛
    FileNotFoundError（早于绑端口、早于 serve_forever），避免误建空库掩盖采集失败。"""
    path = Path(db_path) if db_path else DEFAULT_DB
    probe = connect_readonly(path)   # 库不存在 → FileNotFoundError，且不会建库
    probe.close()
    httpd = ThreadingHTTPServer((host, port), make_handler(path))
    print(f"hermes board serving http://{host}:{port}  (只读看板，Ctrl+C 退出)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()
