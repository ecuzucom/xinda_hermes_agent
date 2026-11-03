"""遥测事件流：与 qoder-cn segments 同构的 JSONL（ts/seq/level/type/turn_id/…/data）。

agentboard 的采集器按同一 schema 解析，因此 oagent 的每次会话、任务、
模型请求、工具调用、权限确认都会出现在统一看板上。
"""
from __future__ import annotations

import json
import os
from datetime import datetime

from . import config


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class Telemetry:
    def __init__(self, path, echo=False):
        self.path = path
        self.echo = echo
        self.seq = 0
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8")

    def emit(self, type_, data=None, level="info", turn_id=None,
             loop_id=None, request_id=None, tool_call_id=None):
        self.seq += 1
        rec = {"ts": _now_iso(), "seq": self.seq, "level": level, "type": type_}
        if turn_id is not None:
            rec["turn_id"] = turn_id
        if loop_id is not None:
            rec["loop_id"] = loop_id
        if request_id is not None:
            rec["request_id"] = request_id
        if tool_call_id is not None:
            rec["tool_call_id"] = tool_call_id
        # 落盘前脱敏：事件 data 里常夹带 shell 命令 / 工具参数 / 模型报错原文
        rec["data"] = config.redact(data) if isinstance(data, dict) else {}
        line = json.dumps(rec, ensure_ascii=False, default=str)
        try:
            self._fh.write(line + "\n")
            self._fh.flush()
        except Exception:
            pass
        if self.echo:
            print(f"[event] {type_} {json.dumps(rec['data'], ensure_ascii=False)[:200]}")
        return rec

    def close(self):
        try:
            self._fh.close()
        except Exception:
            pass
