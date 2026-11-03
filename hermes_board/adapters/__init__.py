"""各 CLI 形态适配器：把不同厂商的会话文件压成统一事件流。

约定：每个适配器暴露 `parse(path, **kw) -> list[SessionDoc]`，只读源文件。
"""
from __future__ import annotations

from . import anthropic, codex, hermes, openclaw, opencode, qoder  # noqa: F401

PARSERS = {
    "openclaw": openclaw.parse,
    "hermes": hermes.parse,
    "codex": codex.parse,
    "anthropic": anthropic.parse,
    "opencode": opencode.parse,
    "qoder": qoder.parse,
}

__all__ = ["PARSERS", "anthropic", "codex", "hermes", "openclaw", "opencode", "qoder"]