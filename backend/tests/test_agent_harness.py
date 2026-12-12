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


def make_flow(events, closed):
    from app.domain.services.flows.agentscope_flow import AgentScopeFlow

    async def stream(message):
        try:
            for event in events:
                yield event
        finally:
            closed.set()

    flow = AgentScopeFlow.__new__(AgentScopeFlow)
    flow._agent = SimpleNamespace(reply_stream=stream)
    flow._tool_names = {}
    flow._skill_registry = None
    flow._needs_fresh_agent = False
    return flow


async def test_interleaved_calls_keep_arguments_and_sdk_failures():
    from agentscope.event import ToolCallStartEvent, ToolCallDeltaEvent, ToolResultEndEvent
    from agentscope.message import ToolResultState
    from app.domain.models.message import Message
    from app.domain.models.event import ToolStatus, ToolEvent

    events = []
    for name in ["left", "right"]:
        events.append(ToolCallStartEvent(reply_id="r", tool_call_id=name, tool_call_name=name))
        for delta in ['{"name":', f'"{name}"}}']:
            events.append(ToolCallDeltaEvent(reply_id="r", tool_call_id=name, delta=delta))
    for name in ["right", "left"]:
        events.append(ToolResultEndEvent(reply_id="r", tool_call_id=name, state=ToolResultState.ERROR))
    flow = make_flow(events, asyncio.Event())
    completed = [e async for e in flow.run(Message(message="run"))
                 if isinstance(e, ToolEvent) and e.status == ToolStatus.CALLED]
    assert [e.function_args["name"] for e in completed] == ["right", "left"]
    assert all(not e.function_result.success for e in completed)


async def test_closing_a_partially_read_turn_closes_the_sdk_stream():
    from agentscope.event import TextBlockDeltaEvent
    from app.domain.models.message import Message

    closed = asyncio.Event()
    flow = make_flow([TextBlockDeltaEvent(reply_id="r", block_id="b", delta="part")], closed)
    turn = flow.run(Message(message="run"))
    assert (await anext(turn)).delta == "part"
    await turn.aclose()
    assert closed.is_set()


async def test_history_keeps_file_only_input_and_caps_longest_message():
    from app.domain.services.agent_task_runner import AgentTaskRunner, MAX_CONVERSATION_HISTORY_CHARS
    from app.domain.models.event import MessageEvent
    from app.domain.models.file import FileInfo

    runner = AgentTaskRunner.__new__(AgentTaskRunner)
    runner._session_id = "session"
    session = SimpleNamespace(events=[
        MessageEvent(message="x" * 20000, role="assistant"),
        MessageEvent(message="", role="user", attachments=[FileInfo(filename="ring.dxf")]),
    ])
    runner._session_repository = SimpleNamespace(find_by_id=AsyncMock(return_value=session))
    history = await runner._build_conversation_history(None)
    assert "ring.dxf" in history[-1]["content"]
    assert sum(len(item["content"]) for item in history) == MAX_CONVERSATION_HISTORY_CHARS


async def test_dxf_output_path_is_uploaded_once():
    from app.domain.services.agent_task_runner import AgentTaskRunner
    from app.domain.models.event import ToolStatus

    runner = AgentTaskRunner.__new__(AgentTaskRunner)
    runner._sync_cad_output_file = AsyncMock(return_value=None)
    path = "/tmp/part.dxf"
    event = SimpleNamespace(status=ToolStatus.CALLED, tool_name="cad", function_result={
        "success": True, "data": {"file": path, "output_path": path, "validation": {"file": path}},
    })
    await runner._sync_cad_result_files(event)
    runner._sync_cad_output_file.assert_awaited_once_with(path)


async def test_mcp_closes_even_when_sandbox_teardown_fails():
    from app.domain.services.agent_task_runner import AgentTaskRunner

    runner = AgentTaskRunner.__new__(AgentTaskRunner)
    runner._sandbox = SimpleNamespace(destroy=AsyncMock(side_effect=RuntimeError("sandbox")))
    runner._mcp_tool = SimpleNamespace(cleanup=AsyncMock())
    with pytest.raises(RuntimeError, match="sandbox"):
        await runner.destroy()
    runner._mcp_tool.cleanup.assert_awaited_once()


async def test_stalled_response_stops_once_and_closes_stream():
    from app.domain.models.message import Message
    from app.domain.models.event import ErrorEvent

    closed = asyncio.Event()

    async def stalled(message):
        try:
            await asyncio.Event().wait()
            yield None
        finally:
            closed.set()

    flow = make_flow([], closed)
    flow._agent.reply_stream = stalled
    flow._idle_timeout = 0.02
    events = [event async for event in flow.run(Message(message="test"))]
    assert len(events) == 1 and isinstance(events[0], ErrorEvent)
    assert flow.is_done() and closed.is_set()


def test_waiting_jobs_retain_the_exact_continuation_and_revision():
    from app.domain.services.agent_task_runner import _cad_job_history

    event = SimpleNamespace(function_name="cad_v2_edit", function_result={"data": {
        "job_id": "job1", "document_id": "part", "status": "awaiting_input",
        "job": {"base_revision": "r1"},
    }})
    history = _cad_job_history(event)
    assert "clarification_job_id=job1" in history and "expected_revision=r1" in history
    event.function_result["data"]["status"] = "completed"
    assert "clarification_job_id" not in _cad_job_history(event)


async def test_interrupted_turn_rebuilds_agent_before_next_request(monkeypatch):
    from agentscope.event import TextBlockDeltaEvent
    from app.domain.models.message import Message
    from app.domain.models.event import DoneEvent
    from app.domain.services.flows import agentscope_flow

    stream = [TextBlockDeltaEvent(reply_id="reply", block_id="block", delta="partial")]
    flow = make_flow(stream, asyncio.Event())
    flow._agent_options = {}
    initial = flow.run(Message(message="first"))
    await anext(initial)
    await initial.aclose()

    replacement = make_flow([], asyncio.Event())._agent
    monkeypatch.setattr(agentscope_flow, "Agent", lambda: replacement)
    resumed = [event async for event in flow.run(Message(message="second"))]
    assert flow._agent is replacement
    assert isinstance(resumed[-1], DoneEvent)
    assert not flow._needs_fresh_agent
