"""端到端验收：fake Ollama 的 `run → ingest → analyze → report / 只读 API` 全链路。

钉住 Task 12 的交付面与「可观测 / 只读」两条铁律：
1. 三条链路（success / denied / timeout）跑真实 oagent Agent + FakeOllama，落真实
   会话与 segments 文件；ingest → refresh 派生出九态 task、失败证据、可筛选 KPI，
   analyze 从聚集失败沉淀经验候选；report 与只读 Web API 都能读回同一批事实；
2. **原始文件零副作用**：跑完整链路前后，messages/context/compactions/segments 的
   SHA-256 逐字节一致——观察层只读，误写会立刻被这条抓到；
3. 打包入口：pyproject 声明 `oagent = "oagent.cli:main"` console script，且 setuptools
   packages 收录 `oagent*`（安装后 `python3 -m oagent` 与 `oagent` 命令都可用）。

全程临时 HOME + 合成事件，不联网、不读真实 ~/.oagent。
跑法：cd 工程根 && PYTHONPATH=. python3 -m pytest tests/test_oagent_board_e2e.py -q
"""
from __future__ import annotations

import hashlib
import http.client
import json
import sys
import threading
from pathlib import Path
from urllib.parse import quote
from http.server import ThreadingHTTPServer

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

try:  # 3.11+ 内置；3.10 回落到随测试环境安装的 tomli（不引入运行时依赖）
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - 版本相关
    import tomli as tomllib

from oagent import config, session as session_mod
from oagent.agent import Agent
from oagent.ollama import ModelError

from hermes_board import errors, sources, states
from hermes_board.ingest import run_ingest
from hermes_board.kpi import kpi
from hermes_board.reflection import evidence_bundle
from hermes_board.report import build_summary, generate, refresh
from hermes_board.server import make_handler
from hermes_board.store import connect, fetch_all, fetch_one, init_db


class FakeOllama:
    """按脚本返回预设响应；元素是 dict 则返回，是 Exception 则抛出。"""

    def __init__(self, script):
        self.script = list(script)

    def chat(self, model, messages, **kw):
        if not self.script:
            raise AssertionError("fake Ollama 脚本已耗尽")
        nxt = self.script.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _resp(content="", tool_calls=None, in_tok=10, out_tok=5):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"message": msg, "done": True,
            "done_reason": "tool_calls" if tool_calls else "stop",
            "prompt_eval_count": in_tok, "eval_count": out_tok, "model": "m"}


def _tool(name, args, tcid="tc1"):
    return {"id": tcid, "function": {"name": name, "arguments": args}}


def _run_turn(tmp_home, monkeypatch, script, *, interactive=True, mode="ask"):
    """在临时 OAGENT_HOME 下跑一个真实 Agent turn，返回 (sid, result)。"""
    monkeypatch.setattr(config, "SESSIONS_DIR", str(tmp_home / ".oagent" / "sessions"))
    monkeypatch.setattr(config, "LOGS_ROOT",
                        str(tmp_home / ".oagent" / "logs" / "sessions"))
    s = session_mod.Session.create(str(tmp_home), "m", mode)
    a = Agent(s, FakeOllama(script), model="m", quiet=True,
              interactive=interactive, mode=mode,
              task_type="fix", prompt_profile="strict")
    r = a.run_turn("统一任务类型便于聚合")
    a.close()
    s.save_meta()
    return s.sid, r


@pytest.fixture
def oagent_home(tmp_path, monkeypatch):
    """三条终态链路：success / denied（非交互写文件被拒）/ timeout（模型读超时）。"""
    home = tmp_path / "ohome"
    _run_turn(home, monkeypatch, [_resp(content="搞定")])
    monkeypatch.setitem(__import__("oagent.tools", fromlist=["HANDLERS"]).HANDLERS,
                        "write_file", lambda args, cwd: (True, "ok", {}))
    _run_turn(home, monkeypatch,
              [_resp(tool_calls=[_tool("write_file", {"path": "x.txt", "content": "y"})]),
               _resp(content="不该走到这")], interactive=False, mode="ask")
    _run_turn(home, monkeypatch,
              [ModelError("timeout: read timed out", error_type="service_timeout")])
    # 观察层用同一份临时 HOME 定位 .oagent 源。SOURCES 的 roots 是模块加载时
    # 拼好的绝对路径，改 HOME 不生效，必须逐项重建 roots（monkeypatch 作用域内自动还原）。
    old_home = sources.HOME
    monkeypatch.setattr(sources, "HOME", home)
    for spec in sources.SOURCES.values():
        monkeypatch.setitem(spec, "roots",
                            [home / str(r).split(str(old_home) + "/", 1)[-1]
                             for r in spec["roots"]])
    return home


def _sha_map(root: Path) -> dict[str, str]:
    """把 root 下所有原始文件的 SHA-256 摊成 {相对路径: 摘要}。"""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _db(oagent_home, tmp_path):
    conn = connect(tmp_path / "board.db")
    init_db(conn)
    run_ingest(conn, clis=["oagent"])
    refresh(conn)
    return conn


# ── 全链路：派生九态 / 失败证据 / 可筛选 KPI / 经验候选 ──────────────────


def test_chain_derives_terminal_states_and_evidence(oagent_home, tmp_path):
    conn = _db(oagent_home, tmp_path)
    statuses = {r["status"] for r in fetch_all(conn, "SELECT status FROM tasks")}
    assert {"success", "denied", "timeout"} <= statuses
    # 九态是唯一真源；STATUS_LABEL 除九态外多一个 unknown 兑底标签
    assert len(errors.TASK_STATUSES) == 9
    assert set(errors.TASK_STATUSES) <= set(errors.STATUS_LABEL)
    # 每条 task 都带本回合任务画像（一个 turn = 一个 task）
    profs = {r["prompt_profile"] for r in fetch_all(conn, "SELECT prompt_profile FROM tasks")}
    assert profs == {"strict"}
    denied = fetch_one(conn, "SELECT * FROM tasks WHERE status='denied'")
    assert denied["error_type"]
    assert denied["duration_ms"] is not None
    conn.close()


def test_chain_kpi_and_summary_share_scope(oagent_home, tmp_path):
    conn = _db(oagent_home, tmp_path)
    k = kpi(conn, {"cli": "oagent"})
    assert k["tasks"] == 3
    for st in ("success", "denied", "timeout"):
        assert k["status_breakdown"].get(st) == 1
    summary = build_summary(conn, {"cli": "oagent"})
    assert summary["kpi"]["tasks"] == k["tasks"]
    # analyze 从聚集失败（3 个 fix 里 2 个失败）沉淀出规则经验候选
    cands = fetch_all(conn, "SELECT status FROM lessons")
    assert cands and all(c["status"] in ("candidate", "approved", "rejected") for c in cands)
    conn.close()


def test_chain_report_files_written(oagent_home, tmp_path):
    conn = _db(oagent_home, tmp_path)
    out_dir = tmp_path / "reports"
    paths = generate(conn, out_dir, ("md", "json"), filters={"cli": "oagent"})
    assert any(p.suffix == ".md" for p in paths) and any(p.suffix == ".json" for p in paths)
    md = next(p for p in paths if p.suffix == ".md").read_text(encoding="utf-8")
    assert "被拒绝" in md or "denied" in md   # 终态在报告里可见
    conn.close()


def test_evidence_bundle_feeds_reflection(oagent_home, tmp_path):
    conn = _db(oagent_home, tmp_path)
    bundle = evidence_bundle(conn, filters={"cli": "oagent"})
    assert bundle["tasks"]
    assert set(bundle["evidence_ids"]) >= {t["task_id"] for t in bundle["tasks"]}
    # 反思输入是派生摘要，不含原始转录长文
    assert "SENTINEL" not in bundle["prompt"]
    conn.close()


# ── 只读 API：GET 读回同一批事实，写方法 405 ─────────────────────────────


def test_readonly_api_serves_chain(oagent_home, tmp_path):
    conn = _db(oagent_home, tmp_path)
    db_path = tmp_path / "board.db"
    conn.close()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(db_path))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    try:
        def get(path):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request("GET", path)
            resp = c.getresponse()
            body = resp.read().decode("utf-8")
            c.close()
            return resp.status, body

        st, body = get("/api/summary?cli=oagent")
        assert st == 200 and json.loads(body)["kpi"]["tasks"] == 3
        st, body = get("/api/tasks?cli=oagent")
        rows = json.loads(body)
        assert {r["status"] for r in rows} >= {"success", "denied", "timeout"}
        denied_id = next(r["task_id"] for r in rows if r["status"] == "denied")
        # task_id 含 '#'（会被当 URL 片段），与前端 encodeURIComponent 一致需转义
        st, body = get("/api/task?id=" + quote(denied_id, safe=""))
        detail = json.loads(body)
        assert set(detail) >= {"task", "tool_calls", "model_calls", "events"}
        assert detail["task"]["status"] == "denied"
        # 只读：写方法一律 405
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("POST", "/api/summary")
        assert c.getresponse().status == 405
        c.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


# ── 只读保证：跑完整链路前后原始文件逐字节一致 ────────────────────────────


def test_original_files_unchanged_by_observation(oagent_home, tmp_path):
    before = _sha_map(oagent_home / ".oagent")
    assert before, "没落任何原始文件，夹具没跑起来"
    conn = _db(oagent_home, tmp_path)
    generate(conn, tmp_path / "reports", ("md", "json"))
    build_summary(conn, None)
    states.anomalies(conn)
    conn.close()
    after = _sha_map(oagent_home / ".oagent")
    assert after == before, "观察层改动了原始文件（应只读）"


# ── 打包：console script + 包收录 ─────────────────────────────────────────


def test_packaging_declares_oagent_entrypoint():
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    scripts = data["project"]["scripts"]
    assert scripts.get("oagent") == "oagent.cli:main"
    include = data["tool"]["setuptools"]["packages"]["find"]["include"]
    assert any(p.startswith("oagent") for p in include), include
