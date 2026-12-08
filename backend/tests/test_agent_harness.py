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
