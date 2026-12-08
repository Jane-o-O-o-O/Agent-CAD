from __future__ import annotations

import inspect
import logging
import json
from typing import Any, Callable

from agentscope.message import TextBlock, ToolResultState
from agentscope.permission import PermissionBehavior, PermissionDecision
from agentscope.tool import FunctionTool, Toolkit, ToolChunk

from app.domain.models.tool_result import ToolResult
from app.domain.services.tools.base import BaseToolkit, Tool


class AutoAllowFunctionTool(FunctionTool):
    async def check_permissions(self, *_args: Any, **_kwargs: Any) -> PermissionDecision:
        return PermissionDecision(
            behavior=PermissionBehavior.ALLOW,
            message="Allowed by backend sandbox/tool boundary.",
        )


class SchemaBackedFunctionTool(AutoAllowFunctionTool):
    """FunctionTool variant that uses an externally supplied JSON schema."""

    def __init__(
        self,
        func: Callable[..., Any],
        name: str,
        description: str,
        input_schema: dict[str, Any],
        is_concurrency_safe: bool = False,
    ) -> None:
        super().__init__(
            func=func,
            name=name,
            description=description,
            is_concurrency_safe=is_concurrency_safe,
        )
        self.input_schema = input_schema


def _tool_result_to_text(result: Any) -> str:
    if isinstance(result, ToolResult):
        return result.model_dump_json()
    if hasattr(result, "model_dump_json"):
        return result.model_dump_json()
    if isinstance(result, (dict, list)):
        return json.dumps(result, ensure_ascii=False)
    return str(result)


async def _invoke(toolkit: str, name: str, invoke: Callable[..., Any], /, **arguments: Any) -> ToolChunk:
    try:
        result = await invoke(**arguments)
        text = _tool_result_to_text(result)
    except Exception as exc:
        logging.getLogger(__name__).warning("Tool %s failed (%s)", name, type(exc).__name__)
        result = ToolResult(success=False, message=f"Tool {name} failed ({type(exc).__name__}).")
        text = result.model_dump_json()
    failed = (isinstance(result, ToolResult) and not result.success) or (
        isinstance(result, dict) and result.get("success") is False
    )
    return ToolChunk(
        content=[TextBlock(text=text)],
        state=ToolResultState.ERROR if failed else ToolResultState.SUCCESS,
        metadata={"toolkit": toolkit, "tool_name": name, "raw_result": result},
    )


def _make_tool_callable(tool: Tool) -> Callable[..., Any]:
    async def call_tool(**kwargs: Any) -> ToolChunk:
        return await _invoke(tool.toolkit.name, tool.name, tool.ainvoke, **kwargs)

    call_tool.__name__ = tool.name
    call_tool.__doc__ = tool.description
    call_tool.__annotations__ = {
        name: parameter.annotation
        for name, parameter in tool.signature.parameters.items()
        if parameter.annotation is not inspect.Parameter.empty
    }
    call_tool.__signature__ = tool.signature
    return call_tool


def _make_schema_tool_callable(toolkit: Any, tool_name: str) -> Callable[..., Any]:
    async def call_tool(**kwargs: Any) -> ToolChunk:
        async def invoke(**arguments):
            return await toolkit.invoke_function(tool_name, **arguments)

        return await _invoke(toolkit.name, tool_name, invoke, **kwargs)

    call_tool.__name__ = tool_name
    return call_tool


def create_agentscope_toolkit(toolkits: list[BaseToolkit]) -> Toolkit:
    """Wrap backend toolkits for AgentScope."""
    tools = []
    owners: dict[str, str] = {}
    for toolkit in toolkits:
        for item in toolkit.get_tools():
            name = item.get("function", {}).get("name") if isinstance(item, dict) else item.name
            if not name:
                continue
            if name in owners:
                raise ValueError(f"Duplicate tool {name} in {owners[name]} and {toolkit.name}")
            owners[name] = toolkit.name
            if isinstance(item, dict):
                function_schema = item.get("function", {})
                tool_name = name
                tools.append(
                    SchemaBackedFunctionTool(
                        func=_make_schema_tool_callable(toolkit, tool_name),
                        name=tool_name,
                        description=function_schema.get("description", ""),
                        input_schema=function_schema.get(
                            "parameters",
                            {"type": "object", "properties": {}},
                        ),
                    ),
                )
                continue

            adapted = AutoAllowFunctionTool(
                func=_make_tool_callable(item),
                name=item.name,
                description=item.description,
                is_concurrency_safe=False,
            )
            # A user reply is an external result, so the SDK must stop this turn.
            if toolkit.name == "message" and item.name == "message_ask_user":
                adapted.is_external_tool = True
            tools.append(adapted)
    return Toolkit(tools=tools)
