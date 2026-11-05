"""遥测事件流：版本化 JSONL（oagent.events.v1），一行一事件、逐行 flush。

与 qoder-cn segments 同构，agentboard 采集器按同一 schema 解析。信封固定含
schema_version/event_id/ts/seq/level/type/session_id/run_id，turn/loop/request/
tool_call 为可选关联字段。

写失败必须可见：write/flush 异常包成 TelemetryError 上抛（保留原异常链），
绝不返回一个「表面成功」的事件——否则看板会统计到根本没落盘的假成功任务。
落盘前递归脱敏并限制单串大小，凭据与超长原文不进日志。
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime

from . import config

SCHEMA_VERSION = "oagent.events.v1"
STR_CAP = 4000            # 单串上限：工具输出/报错原文再长也只留够定位的前若干字符


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _cap_str(text):
    if len(text) <= STR_CAP:
        return text
    marker = f"…[截断 {len(text) - STR_CAP} 字符]"
    return text[: max(0, STR_CAP - len(marker))] + marker


def _shrink(obj):
    """递归限制字符串大小（脱敏已由 config.redact 做过，这里只管体积）。"""
    if isinstance(obj, str):
        return _cap_str(obj)
    if isinstance(obj, dict):
        return {k: _shrink(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_shrink(v) for v in obj]
    return obj


class TelemetryError(RuntimeError):
    """事件写入失败：调用方须据此以 failed + telemetry_write_failed 收口。"""


class Telemetry:
    def __init__(self, path, echo=False, session_id="", run_id=""):
        self.path = path
        self.echo = echo
        self.session_id = session_id
        self.run_id = run_id
        self.seq = 0
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._fh = open(path, "a", encoding="utf-8")

    def emit(self, type_, data=None, level="info", turn_id=None,
             loop_id=None, request_id=None, tool_call_id=None):
        """写一条事件；落盘失败抛 TelemetryError，不返回成功记录。"""
        self.seq += 1
        rec = {
            "schema_version": SCHEMA_VERSION,
            "event_id": f"{self.run_id}-s{self.seq}-{uuid.uuid4().hex[:8]}",
            "ts": _now_iso(), "seq": self.seq, "level": level, "type": type_,
            "session_id": self.session_id, "run_id": self.run_id,
        }
        if turn_id is not None:
            rec["turn_id"] = turn_id
        if loop_id is not None:
            rec["loop_id"] = loop_id
        if request_id is not None:
            rec["request_id"] = request_id
        if tool_call_id is not None:
            rec["tool_call_id"] = tool_call_id
        # 落盘前脱敏 + 限长：事件 data 常夹带 shell 命令 / 工具参数 / 模型报错原文
        rec["data"] = _shrink(config.redact(data)) if isinstance(data, dict) else {}
        line = json.dumps(rec, ensure_ascii=False, default=str)
        try:
            self._fh.write(line + "\n")
            self._fh.flush()
        except Exception as exc:
            raise TelemetryError(f"遥测写入失败: {type_} @ {self.path}: {exc}") from exc
        if self.echo:
            print(f"[event] {type_} {json.dumps(rec['data'], ensure_ascii=False)[:200]}")
        return rec

    def close(self):
        try:
            self._fh.close()
        except Exception:
            pass
