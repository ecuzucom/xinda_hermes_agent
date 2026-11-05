"""hermes `messages.tool_calls` 的两种形态都要能取出工具名与入参。

背景（2026-11-05 实测）：本机 hermes state.db 里 2243/2243 个调用元素是 Responses-API
嵌套形态 `{"call_id","function":{"arguments","name"},"id","response_item_id","type"}`，
而适配器只读顶层 `name`/`arguments`，于是看板上一半的工具调用记成 `tool_name='unknown'`、
入参为空；`mark_repeats` 明确跳过 `input_digest` 为空的调用，重复调用（轮次效率的头号
抓手）因此整片无数据。这两条用例钉住「嵌套形态有名有参」与「扁平形态不被改坏」。
"""
from __future__ import annotations

import json

from hermes_board.adapters.hermes import _events_from_message
from hermes_board.util import digest

_MSG = ("sess", "assistant", "content", None, None, 1730000000, 10, "stop", None)


def _row(tool_calls):
    return (_MSG[0], _MSG[1], _MSG[2], _MSG[3],
            json.dumps(tool_calls, ensure_ascii=False), *_MSG[5:])


def _tools(events):
    return [e for e in events if e.kind == "tool_call"]


def test_responses_api_nested_form_yields_name_and_inputs():
    call = {
        "call_id": "call_1",
        "id": "fc_1",
        "response_item_id": "fc_1",
        "type": "function",
        "function": {"name": "search_files", "arguments": '{"pattern":"repeat_key"}'},
    }
    tools = _tools(_events_from_message(_row([call])))
    assert len(tools) == 1
    ev = tools[0]
    assert ev.tool["name"] == "search_files"
    assert ev.tool["input_head"] == '{"pattern":"repeat_key"}'
    assert ev.tool["input_digest"] == digest('{"pattern":"repeat_key"}')
    assert ev.tool["id"] == "fc_1"


def test_flat_form_still_works():
    call = {"name": "read_file", "arguments": {"path": "docs/README.md"}}
    tools = _tools(_events_from_message(_row([call])))
    assert len(tools) == 1
    assert tools[0].tool["name"] == "read_file"
    assert "docs/README.md" in tools[0].tool["input_head"]


def test_no_name_anywhere_is_the_only_unknown():
    call = {"type": "function", "function": {"arguments": "{}"}}
    tools = _tools(_events_from_message(_row([call])))
    assert tools[0].tool["name"] == "unknown"
