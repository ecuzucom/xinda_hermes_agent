"""各 CLI 形态适配器：把不同厂商的会话文件压成统一事件流。

两类契约，按源的形态分开：
- `PARSERS[shape](path, **kw) -> list[SessionDoc]`：会话型源（各家转录 jsonl、
  事件流 segments、hermes 的 sqlite 行）。派生层再从事件流切出 tasks /
  tool_calls / model_calls。
- `TASK_PARSERS[shape](path, **kw) -> list[dict]`：任务清单型源（qoder-cn 的规划态
  任务卡），直接产出 tasks 行——一张卡不是一个会话，硬塞进 SessionDoc 会让
  会话列表被规划态污染。

所有适配器只读源文件。
"""
from __future__ import annotations

from . import (anthropic, codex, hermes, openclaw, opencode,  # noqa: F401
               plan, qoder, segments)

PARSERS = {
    "openclaw": openclaw.parse,
    "hermes": hermes.parse,
    "codex": codex.parse,
    "anthropic": anthropic.parse,
    "opencode": opencode.parse,
    "qoder": qoder.parse,
    "segments": segments.parse,
}

TASK_PARSERS = {
    "plan": plan.parse_tasks,
}

__all__ = ["PARSERS", "TASK_PARSERS", "anthropic", "codex", "hermes", "openclaw",
           "opencode", "plan", "qoder", "segments"]
