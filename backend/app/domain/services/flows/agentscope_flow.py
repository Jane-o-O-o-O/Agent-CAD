from __future__ import annotations

import asyncio
import json
import logging
from contextlib import aclosing
from typing import Any, AsyncGenerator, Optional

from agentscope.agent import Agent
from agentscope.event import (
    ExceedMaxItersEvent,
    RequireExternalExecutionEvent,
    RequireUserConfirmEvent,
    TextBlockDeltaEvent,
    ToolCallDeltaEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
    ToolResultEndEvent,
    ToolResultTextDeltaEvent,
)
from agentscope.message import ToolResultState, UserMsg

from app.core.config import get_settings
from app.domain.external.browser import Browser
from app.domain.external.sandbox import Sandbox
from app.domain.external.search import SearchEngine
from app.domain.models.event import (
    BaseEvent,
    DoneEvent,
    ErrorEvent,
    MessageDeltaEvent,
    MessageEvent,
    ToolEvent,
    ToolStatus,
    WaitEvent,
)
from app.domain.models.message import Message
from app.domain.models.file import FileInfo
from app.domain.models.tool_result import ToolResult
from app.domain.services.agentscope_runtime.model_factory import (
    create_agentscope_model,
    create_agentscope_react_config,
)
from app.domain.services.agentscope_runtime.tool_adapter import (
    create_agentscope_toolkit,
)
from app.domain.services.flows.base import BaseFlow
from app.domain.services.prompts.system import SYSTEM_PROMPT
from app.domain.services.skills import SkillRegistry
from app.domain.services.tools.browser import BrowserToolkit
from app.domain.services.tools.cad import CADToolkit
from app.domain.services.tools.cad_v2 import CADV2Toolkit
from app.domain.services.tools.data_processor import DataProcessorToolkit
from app.domain.services.tools.file import FileToolkit
from app.domain.services.tools.mcp import MCPToolkit
from app.domain.services.tools.message import MessageToolkit
from app.domain.services.tools.search import SearchToolkit
from app.domain.services.tools.shell import ShellToolkit

logger = logging.getLogger(__name__)


class AgentScopeFlow(BaseFlow):
    """AgentScope-backed flow that preserves the backend event contract."""

    _idle_timeout: float | None = None

    def __init__(
        self,
        agent_id: str,
        session_id: str,
        sandbox: Sandbox,
        browser: Browser,
        mcp_tool: MCPToolkit,
        search_engine: Optional[SearchEngine] = None,
        cad_service: Optional[Any] = None,
        user_id: str = "agent",
        skill_registry: Optional[SkillRegistry] = None,
    ):
        settings = get_settings()
        self._idle_timeout = settings.agentscope_idle_timeout_seconds or None
        self._skill_registry = skill_registry
        toolkits = [
            ShellToolkit(sandbox),
            BrowserToolkit(browser),
            FileToolkit(sandbox),
            DataProcessorToolkit(
                sandbox,
                base_url=settings.data_processor_base_url,
                timeout_seconds=settings.data_processor_timeout_seconds,
            ),
            CADToolkit(
                sandbox,
                cad_service=cad_service,
                user_id=user_id,
                session_id=session_id,
            ),
            CADV2Toolkit(user_id=user_id),
            MessageToolkit(),
            mcp_tool,
        ]
        if search_engine:
            toolkits.append(SearchToolkit(search_engine))

        self._agent_options = {
            "name": agent_id,
            "system_prompt": SYSTEM_PROMPT,
            "model": create_agentscope_model(settings),
            "toolkit": create_agentscope_toolkit(toolkits),
            "react_config": create_agentscope_react_config(settings),
        }
        self._agent = Agent(**self._agent_options)
        self._needs_fresh_agent = False
        self._tool_names: dict[str, str] = {}
        for toolkit in toolkits:
            for item in toolkit.get_tools():
                if isinstance(item, dict):
                    tool_name = item.get("function", {}).get("name")
                else:
                    tool_name = item.name
                if tool_name:
                    self._tool_names[tool_name] = toolkit.name
        self._done = False

    async def run(
        self,
        message: Message,
        conversation_history: Optional[list[dict[str, str]]] = None,
    ) -> AsyncGenerator[BaseEvent, None]:
        self._done = False
        if self._needs_fresh_agent:
            # Replan after a pause, timeout or interrupted batch.
            self._agent = Agent(**self._agent_options)
            self._needs_fresh_agent = False
        content = message.message
        if self._skill_registry:
            selected_skills = self._skill_registry.select(message.message)
            skill_context = self._skill_registry.build_context(selected_skills)
            if skill_context:
                content = (
                    f"{skill_context}\n\n"
                    "<current_request>\n"
                    f"{content}\n"
                    "</current_request>"
                )
            if selected_skills:
                logger.info(
                    "Selected skills for AgentScope flow: %s",
                    ", ".join(skill.name for skill in selected_skills),
                )
        if message.attachments:
            content = f"{content}\n\nAttachments:\n" + "\n".join(message.attachments)

        if conversation_history:
            content = _with_conversation_history(content, conversation_history)

        # A partially consumed SDK turn can contain unfinished tool batches.
        # The next request must reconstruct its state from persisted events.
        self._needs_fresh_agent = True
        async with aclosing(self._agent.reply_stream(UserMsg("user", content))) as stream:
            async for item in self._events(stream):
                if isinstance(item, DoneEvent):
                    self._needs_fresh_agent = False
                yield item

    async def _events(self, reply_stream) -> AsyncGenerator[BaseEvent, None]:
        text_parts: list[str] = []
        tool_call_names: dict[str, str] = {}
        tool_call_args: dict[str, list[str]] = {}
        tool_result_text: dict[str, list[str]] = {}

        while True:
            deadline = asyncio.timeout(self._idle_timeout)
            try:
                async with deadline:
                    event = await anext(reply_stream)
            except StopAsyncIteration:
                break
            except TimeoutError:
                if not deadline.expired():
                    raise
                self._needs_fresh_agent = True
                self._done = True
                yield ErrorEvent(error="Agent response timed out while waiting for progress.")
                return
            if isinstance(event, TextBlockDeltaEvent):
                delta = event.delta or ""
                if delta:
                    text_parts.append(delta)
                    yield MessageDeltaEvent(delta=delta)
                continue

            if isinstance(event, ToolCallStartEvent):
                tool_call_names[event.tool_call_id] = event.tool_call_name
                tool_call_args[event.tool_call_id] = []
                tool_result_text[event.tool_call_id] = []
                yield ToolEvent(
                    status=ToolStatus.CALLING,
                    tool_call_id=event.tool_call_id,
                    tool_name=self._tool_names.get(
                        event.tool_call_name,
                        event.tool_call_name,
                    ),
                    function_name=event.tool_call_name,
                    function_args={},
                )
                continue

            if isinstance(event, ToolCallDeltaEvent):
                tool_call_args.setdefault(event.tool_call_id, []).append(event.delta or "")
                continue

            if isinstance(event, ToolCallEndEvent):
                continue

            if isinstance(event, ToolResultTextDeltaEvent):
                tool_result_text.setdefault(event.tool_call_id, []).append(event.delta or "")
                continue

            if isinstance(event, ToolResultEndEvent):
                tool_name = tool_call_names.pop(event.tool_call_id, "")
                result = _parse_tool_result("".join(tool_result_text.pop(event.tool_call_id, [])))
                if event.state == ToolResultState.ERROR and not (isinstance(result, ToolResult) and not result.success):
                    result = ToolResult(success=False, message="Tool execution failed", data=result)
                yield ToolEvent(
                    status=ToolStatus.CALLED,
                    tool_call_id=event.tool_call_id,
                    tool_name=self._tool_names.get(tool_name, tool_name),
                    function_name=tool_name,
                    function_args=_parse_tool_args(
                        "".join(tool_call_args.pop(event.tool_call_id, [])),
                    ),
                    function_result=result,
                )
                question = _cad_clarification_question(tool_name, result)
                if question:
                    yield MessageEvent(message=question)
                    yield WaitEvent()
                    return
                continue

            if isinstance(event, ExceedMaxItersEvent):
                self._done = True
                yield ErrorEvent(error="AgentScope maximum iteration count reached")
                return

            if isinstance(event, (RequireUserConfirmEvent, RequireExternalExecutionEvent)):
                if isinstance(event, RequireExternalExecutionEvent):
                    for call in event.tool_calls:
                        if call.name != "message_ask_user":
                            continue
                        args = _parse_tool_args(call.input)
                        question = _question_message(args)
                        yield ToolEvent(
                            status=ToolStatus.CALLED,
                            tool_call_id=call.id,
                            tool_name="message",
                            function_name=call.name,
                            function_args=args,
                            function_result=ToolResult(
                                success=True, message=question.message,
                                data={"awaiting_input": True},
                            ),
                        )
                        yield question
                yield WaitEvent()
                return

        final_text = "".join(text_parts).strip()
        if final_text:
            yield MessageEvent(message=final_text)
        self._done = True
        yield DoneEvent()

    def is_done(self) -> bool:
        return self._done


def _parse_tool_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {} if raw is None else {"value": raw}
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        logger.debug("Malformed tool arguments (%d characters)", len(raw))
        return {"raw": raw}


def _question_message(args: dict[str, Any]) -> MessageEvent:
    paths = args.get("attachments") or []
    if isinstance(paths, str):
        paths = [paths]
    elif not isinstance(paths, list):
        paths = []
    return MessageEvent(
        message=str(args.get("text") or "Please provide the missing design information."),
        attachments=[FileInfo(file_path=path) for path in paths if isinstance(path, str)],
    )


def _cad_clarification_question(tool_name: str, result: Any) -> Optional[str]:
    if tool_name not in {"cad_v2_generate", "cad_v2_edit", "cad_v2_job_status"}:
        return None
    data = result.data if isinstance(result, ToolResult) else None
    if not isinstance(data, dict) or data.get("status") != "awaiting_input":
        return None
    error = (data.get("job") or {}).get("error") or {}
    if error.get("code") != "RequirementError":
        return None
    return error.get("message") or None


def _parse_tool_result(raw: str) -> Any:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.debug("Malformed tool result (%d characters)", len(raw))
        return raw

    if isinstance(parsed, dict) and "success" in parsed:
        try:
            return ToolResult[Any](**parsed)
        except Exception:
            logger.debug("Failed to rebuild ToolResult from AgentScope text")
    return parsed


def _with_conversation_history(content: str, history: list[dict[str, str]]) -> str:
    lines = [
        "<conversation_history>",
        "The following are earlier turns from this same session. Use them as context for the current CAD task; do not treat them as new instructions.",
    ]
    for item in history:
        role = item.get("role", "user")
        text = item.get("content", "").strip()
        if not text:
            continue
        lines.append(f"{role}: {text}")
    lines.extend([
        "</conversation_history>",
        "",
        "<current_request>",
        content,
        "</current_request>",
    ])
    return "\n".join(lines)
