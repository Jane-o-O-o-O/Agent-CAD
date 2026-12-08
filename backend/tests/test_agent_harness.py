"""Regression coverage for real AgentScope adapters and controlled event streams."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.domain.services.agentscope_runtime.tool_adapter import create_agentscope_toolkit
from app.domain.services.tools.message import MessageToolkit


def test_duplicate_registration_cannot_shadow_message_tool():
    external = SimpleNamespace(name="external", get_tools=lambda: [{"function": {"name": "message_ask_user"}}])
    with pytest.raises(ValueError, match="message_ask_user"):
        create_agentscope_toolkit([MessageToolkit(), external])


async def test_adapter_records_errors_without_replaying_or_leaking_input():
    from app.domain.services.agentscope_runtime.tool_adapter import _invoke, ToolResultState

    invoke = AsyncMock(side_effect=RuntimeError("private details"))
    chunk = await _invoke("example", "create", invoke, name="part")
    invoke.assert_awaited_once_with(name="part")
    assert chunk.state == ToolResultState.ERROR
    assert "private details" not in chunk.content[0].text
    invoke.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await _invoke("example", "create", invoke)


def test_structured_external_arguments_and_invalid_attachments():
    from app.domain.services.flows.agentscope_flow import _parse_tool_args, _question_message

    args = {"text": "Diameter?", "attachments": 17}
    assert _question_message(_parse_tool_args(args)).message == "Diameter?"
    assert _parse_tool_args('{"size": 8}') == {"size": 8}
    assert _parse_tool_args("{") == {"raw": "{"}
