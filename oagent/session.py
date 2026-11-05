"""会话管理：转录（messages.jsonl）、活跃上下文（context.json）、压缩时间线（compactions.jsonl）、
元数据（meta.json）、遥测段文件定位、恢复。

完整转录只追加、从不因压缩而改写；活跃上下文由 context.json 原子替换承载，恢复时
优先加载与 meta 匹配的 context，缺失/损坏/会话不匹配时回退完整转录并告警，绝不静默丢史。
"""
from __future__ import annotations

import glob
import json
import os
import time
import uuid
import warnings

from . import config

CONTEXT_VERSION = 1


def _atomic_write(path, obj):
    """临时文件 flush+fsync 后 os.replace，避免半写或版本错配。"""
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _ts_iso():
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _run_id():
    from datetime import datetime
    safe = datetime.now().astimezone().strftime("%Y-%m-%dT%H-%M-%S")
    return f"{safe}-oagent-p{os.getpid()}-{uuid.uuid4().hex[:6]}"


class Session:
    def __init__(self, sid, cwd, model, mode, project_id=None, restored=False):
        self.sid = sid
        self.cwd = os.path.realpath(cwd)
        self.model = model
        self.mode = mode
        self.project_id = project_id or config.project_slug(self.cwd)
        self.restored = restored
        self.run_id = _run_id()
        self.dir = os.path.join(config.SESSIONS_DIR, sid)
        self.meta_path = os.path.join(self.dir, "meta.json")
        self.messages_path = os.path.join(self.dir, "messages.jsonl")
        self.context_path = os.path.join(self.dir, "context.json")
        self.compactions_path = os.path.join(self.dir, "compactions.jsonl")
        self.segments_dir = os.path.join(config.LOGS_ROOT, self.project_id, sid, "segments")
        self.events_path = os.path.join(self.segments_dir, f"{self.run_id}.jsonl")
        self.messages = []
        self.context_source = "context"   # resume 时若回退完整转录则改为 "transcript"
        self.created_at = time.time()
        self.turn_count = 0

    # ---- 生命周期 ------------------------------------------------------------
    @classmethod
    def create(cls, cwd, model, mode):
        sid = str(uuid.uuid4())
        s = cls(sid, cwd, model, mode)
        os.makedirs(s.dir, exist_ok=True)
        os.makedirs(s.segments_dir, exist_ok=True)
        s.save_meta()
        return s

    @classmethod
    def resume(cls, sid, model=None, mode=None):
        d = os.path.join(config.SESSIONS_DIR, sid)
        meta_path = os.path.join(d, "meta.json")
        if not os.path.isfile(meta_path):
            matches = sorted(glob.glob(os.path.join(config.SESSIONS_DIR, f"{sid}*", "meta.json")))
            if not matches:
                raise FileNotFoundError(f"会话不存在: {sid}")
            meta_path = matches[-1]
            d = os.path.dirname(meta_path)
            sid = os.path.basename(d)
        with open(meta_path, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
        s = cls(sid, meta.get("cwd") or os.getcwd(), model or meta.get("model"),
                mode or meta.get("mode") or config.DEFAULT_MODE,
                project_id=meta.get("project_id"), restored=True)
        s.created_at = meta.get("created_at") or s.created_at
        s.turn_count = meta.get("turn_count") or 0
        ctx = s._load_context()
        if ctx is not None:
            s.messages = ctx
            s.context_source = "context"
        else:
            s.messages = s._load_messages()
            s.context_source = "transcript"
        os.makedirs(s.dir, exist_ok=True)
        os.makedirs(s.segments_dir, exist_ok=True)
        return s

    def _load_messages(self):
        msgs = []
        try:
            with open(self.messages_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        m = json.loads(line)
                    except Exception:
                        continue
                    m.pop("ts", None)
                    msgs.append(m)
        except FileNotFoundError:
            pass
        return msgs

    def _load_context(self):
        """读 context.json；缺失返回 None（旧会话正常），损坏/版本与会话不匹配则告警后返回 None。"""
        if not os.path.isfile(self.context_path):
            return None
        try:
            with open(self.context_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception as exc:
            warnings.warn(f"context.json 损坏，回退完整转录: {exc}")
            return None
        if (not isinstance(data, dict) or data.get("version") != CONTEXT_VERSION
                or data.get("session_id") != self.sid):
            warnings.warn("context.json 版本/会话不匹配，回退完整转录")
            return None
        msgs = data.get("messages")
        if not isinstance(msgs, list):
            warnings.warn("context.json messages 形态异常，回退完整转录")
            return None
        return msgs

    def _write_context(self):
        os.makedirs(self.dir, exist_ok=True)
        _atomic_write(self.context_path, {
            "version": CONTEXT_VERSION, "session_id": self.sid, "messages": self.messages,
        })

    def replace_context(self, messages, *, summary, trigger, tokens_before, turn_id):
        """压缩后原子替换活跃上下文，并向 compactions.jsonl 追加一条时间线；完整转录不变。"""
        self.messages = list(messages)
        self._write_context()
        rec = {
            "ts": _ts_iso(), "session_id": self.sid, "turn_id": turn_id,
            "trigger": trigger, "summary": config.redact(summary) if summary else summary,
            "tokens_before": tokens_before, "kept": len(self.messages),
            "total_transcript": self._transcript_count(),
        }
        with open(self.compactions_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")

    def _transcript_count(self):
        try:
            with open(self.messages_path, "r", encoding="utf-8") as fh:
                return sum(1 for line in fh if line.strip())
        except FileNotFoundError:
            return 0

    def save_meta(self, title=None):
        meta = {
            "session_id": self.sid, "cli": config.CLI_NAME, "cwd": self.cwd,
            "project_id": self.project_id, "model": self.model, "mode": self.mode,
            "created_at": self.created_at, "updated_at": time.time(),
            "turn_count": self.turn_count, "run_id": self.run_id,
            "restored": self.restored, "version": config.VERSION,
        }
        if title:
            meta["title"] = title
        elif os.path.isfile(self.meta_path):
            try:
                with open(self.meta_path, "r", encoding="utf-8") as fh:
                    old = json.load(fh)
                meta["title"] = old.get("title")
            except Exception:
                pass
        _atomic_write(self.meta_path, meta)

    def append_message(self, msg):
        self.messages.append(msg)
        rec = dict(msg)
        rec["ts"] = _ts_iso()
        os.makedirs(self.dir, exist_ok=True)
        with open(self.messages_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        # 活跃上下文与完整转录同步更新
        self._write_context()

    def next_turn_id(self):
        self.turn_count += 1
        return f"t{self.turn_count}"


def list_sessions(limit=30):
    rows = []
    for meta_path in glob.glob(os.path.join(config.SESSIONS_DIR, "*", "meta.json")):
        try:
            with open(meta_path, "r", encoding="utf-8") as fh:
                m = json.load(fh)
        except Exception:
            continue
        sid = m.get("session_id") or os.path.basename(os.path.dirname(meta_path))
        n_msgs = 0
        msg_path = os.path.join(os.path.dirname(meta_path), "messages.jsonl")
        if os.path.isfile(msg_path):
            with open(msg_path, "r", encoding="utf-8", errors="replace") as fh:
                n_msgs = sum(1 for _ in fh)
        rows.append({
            "session_id": sid, "title": m.get("title") or "(无标题)",
            "model": m.get("model"), "mode": m.get("mode"), "cwd": m.get("cwd"),
            "turns": m.get("turn_count") or 0, "messages": n_msgs,
            "updated_at": m.get("updated_at") or 0,
        })
    rows.sort(key=lambda r: -(r["updated_at"] or 0))
    return rows[:limit]
