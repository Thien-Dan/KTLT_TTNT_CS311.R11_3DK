"""Tool Registry and Execution Dispatcher for Code Review Agent.
Manages tool schemas, Pydantic validation, safe execution, output truncation,
and seamless LangChain BaseTool interoperability.
"""

import inspect
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, get_type_hints

from pydantic import BaseModel, ValidationError

from agent.memory import ExternalMemory


@dataclass
class ToolExecutionResult:
    """Detailed result of a tool execution."""
    tool_name: str
    output: str
    success: bool
    duration_ms: float
    error: str | None = None


@dataclass
class ToolDefinition:
    """Schema and executor for an Agent tool."""
    name: str
    description: str
    parameters: dict[str, Any]
    func: Callable[..., Any]
    args_schema: type[BaseModel] | None = None


class ToolDispatcher:
    """Robust Registry and Execution Engine for tools.
    Provides strict schema validation, exception shielding, and context truncation.
    """

    def __init__(self, max_output_chars: int = 8000, memory: ExternalMemory | None = None) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self.max_output_chars = max_output_chars
        self.memory = memory
        if memory is not None:
            def memory_retriever(ref_id: str, start: int = 0) -> str:
                """Retrieve a 6,000-character slice of an earlier tool result."""
                content = memory.retrieve(ref_id)
                if content is None:
                    raise ValueError("Unknown memory reference")
                if start < 0 or start >= len(content):
                    raise ValueError("Memory offset is out of range")
                return f"[{ref_id}: chars {start}-{min(start + 6000, len(content))} of {len(content)}]\n" + content[start:start + 6000]

            self.register(name="memory_retriever", func=memory_retriever)

    def register(
        self,
        name: str | None = None,
        description: str | None = None,
        args_schema: type[BaseModel] | None = None,
        parameters: dict[str, Any] | None = None,
        func: Callable[..., Any] | None = None,
    ) -> Callable[..., Any]:
        """Register a tool with optional Pydantic args_schema or standard dict schema."""
        def decorator(f: Callable[..., Any]) -> Callable[..., Any]:
            tool_name = name or f.__name__
            tool_desc = (description or f.__doc__ or f"Execute {tool_name}").strip()

            if args_schema is not None:
                schema = self._schema_from_pydantic(args_schema)
            elif parameters is not None:
                schema = parameters
            else:
                schema = self._generate_param_schema(f)

            self._tools[tool_name] = ToolDefinition(
                name=tool_name,
                description=tool_desc,
                parameters=schema,
                func=f,
                args_schema=args_schema,
            )
            return f

        if func is not None:
            return decorator(func)
        return decorator

    def register_langchain_tool(self, lc_tool: Any) -> None:
        """Register a LangChain BaseTool instance into the dispatcher."""
        name = getattr(lc_tool, "name", str(lc_tool))
        description = getattr(lc_tool, "description", "")
        args_schema = getattr(lc_tool, "args_schema", None)
        
        if args_schema:
            schema = self._schema_from_pydantic(args_schema)
        else:
            schema = {"type": "object", "properties": {}}

        def executor(**kwargs: Any) -> Any:
            if hasattr(lc_tool, "invoke"):
                return lc_tool.invoke(kwargs)
            elif hasattr(lc_tool, "run"):
                return lc_tool.run(kwargs)
            return lc_tool(**kwargs)

        self._tools[name] = ToolDefinition(
            name=name,
            description=description,
            parameters=schema,
            func=executor,
            args_schema=args_schema,
        )

    def get_tool(self, name: str) -> ToolDefinition | None:
        """Look up tool by name."""
        return self._tools.get(name)

    def list_tool_names(self) -> list[str]:
        """Return list of all registered tool names."""
        return list(self._tools.keys())

    def copy(self) -> "ToolDispatcher":
        """Copy registry bindings for one isolated review invocation."""
        dispatcher = ToolDispatcher(max_output_chars=self.max_output_chars, memory=self.memory)
        dispatcher._tools = dict(self._tools)
        return dispatcher

    def to_openai_tools(self) -> list[dict[str, Any]]:
        """Export tools formatted for OpenAI / DeepSeek / LiteLLM function calling."""
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
        ]

    def to_prompt_schema(self) -> str:
        """Export tools as readable documentation for prompt injection."""
        lines = []
        for tool in self._tools.values():
            props = tool.parameters.get("properties", {})
            req = tool.parameters.get("required", [])
            lines.append(
                f"- **{tool.name}**: {tool.description}\n"
                f"  Parameters Schema: {json.dumps(props, ensure_ascii=False)}\n"
                f"  Required: {req}"
            )
        return "\n\n".join(lines)

    def dispatch(
        self, tool_name: str, arguments: dict[str, Any] | None = None
    ) -> ToolExecutionResult:
        """Safely execute a tool by name with arguments.
        Performs Pydantic validation if args_schema is present.
        Guarantees no unhandled exceptions are raised to the caller.
        """
        start_time = time.perf_counter()
        args = arguments or {}
        tool = self.get_tool(tool_name)

        if not tool:
            available = ", ".join(self.list_tool_names()) or "No tools registered"
            msg = (
                f"Error: Tool '{tool_name}' not found. "
                f"Available tools: [{available}]. Please use a valid registered tool."
            )
            duration_ms = (time.perf_counter() - start_time) * 1000
            return ToolExecutionResult(
                tool_name=tool_name,
                output=msg,
                success=False,
                duration_ms=duration_ms,
                error=msg,
            )

        # Validate arguments with Pydantic if args_schema is defined
        validated_args = args
        if tool.args_schema is not None:
            try:
                model_instance = tool.args_schema.model_validate(args)
                validated_args = model_instance.model_dump()
            except ValidationError as ve:
                duration_ms = (time.perf_counter() - start_time) * 1000
                err_msg = (
                    f"ValidationError in arguments for tool '{tool_name}': "
                    f"{ve.errors(include_input=False, include_context=False, include_url=False)[:4]}. "
                    f"Expected schema: {json.dumps(tool.parameters)}"
                )
                return ToolExecutionResult(
                    tool_name=tool_name,
                    output=err_msg,
                    success=False,
                    duration_ms=duration_ms,
                    error=err_msg,
                )

        # Execute tool function
        try:
            raw_result = tool.func(**validated_args)
            if isinstance(raw_result, (dict, list)):
                output_str = json.dumps(raw_result, ensure_ascii=False, indent=2)
            else:
                output_str = str(raw_result)

            if self.memory is not None and tool_name != "memory_retriever":
                output_str, _ = self.memory.maybe_store(tool_name, output_str)

            # Truncate if exceeds max_output_chars
            if len(output_str) > self.max_output_chars:
                truncated_len = self.max_output_chars
                output_str = (
                    output_str[:truncated_len]
                    + f"\n\n[Warning: Output truncated to {truncated_len} characters to protect context window]"
                )

            duration_ms = (time.perf_counter() - start_time) * 1000
            return ToolExecutionResult(
                tool_name=tool_name,
                output=output_str,
                success=True,
                duration_ms=duration_ms,
            )
        except TypeError as te:
            duration_ms = (time.perf_counter() - start_time) * 1000
            err_msg = (
                f"TypeError calling tool '{tool_name}': {te}. "
                f"Expected parameters schema: {json.dumps(tool.parameters)}"
            )
            return ToolExecutionResult(
                tool_name=tool_name,
                output=err_msg,
                success=False,
                duration_ms=duration_ms,
                error=str(te),
            )
        except Exception as e:  # noqa: BLE001
            duration_ms = (time.perf_counter() - start_time) * 1000
            err_msg = f"Runtime error executing tool '{tool_name}': {type(e).__name__} - {e!s}"
            return ToolExecutionResult(
                tool_name=tool_name,
                output=err_msg,
                success=False,
                duration_ms=duration_ms,
                error=err_msg,
            )

    def _schema_from_pydantic(self, model: type[BaseModel]) -> dict[str, Any]:
        """Convert a Pydantic model to JSON Schema."""
        if hasattr(model, "model_json_schema"):
            schema = model.model_json_schema()
        else:
            schema = model.schema()
        
        # Clean up definitions or titles if needed
        return {
            "type": "object",
            "properties": schema.get("properties", {}),
            "required": schema.get("required", []),
        }

    def _generate_param_schema(self, func: Callable[..., Any]) -> dict[str, Any]:
        """Generate a basic JSON Schema from Python function signature."""
        import types
        from typing import Union, get_args, get_origin

        sig = inspect.signature(func)
        hints = get_type_hints(func)
        properties: dict[str, Any] = {}
        required: list[str] = []

        for param_name, param in sig.parameters.items():
            if param_name in ("self", "cls"):
                continue
            prop: dict[str, Any] = {"type": "string"}
            annotation = hints.get(param_name, param.annotation)
            origin = get_origin(annotation)
            if origin in (Union, types.UnionType):
                non_none = [arg for arg in get_args(annotation) if arg is not type(None)]
                if len(non_none) == 1:
                    annotation = non_none[0]
                    origin = get_origin(annotation)
            if annotation is int:
                prop["type"] = "integer"
            elif annotation is float:
                prop["type"] = "number"
            elif annotation is bool:
                prop["type"] = "boolean"
            elif annotation is dict or origin is dict:
                prop["type"] = "object"
            elif annotation is list or origin is list:
                prop["type"] = "array"

            properties[param_name] = prop
            if param.default == inspect.Parameter.empty:
                required.append(param_name)

        return {
            "type": "object",
            "properties": properties,
            "required": required,
        }


# Default global dispatcher instance
default_dispatcher = ToolDispatcher()
