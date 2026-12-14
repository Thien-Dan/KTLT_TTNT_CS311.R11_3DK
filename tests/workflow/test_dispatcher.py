"""Unit tests for ToolDispatcher."""

from agent.dispatcher import ToolDispatcher


def test_tool_registration_and_dispatch():
    dispatcher = ToolDispatcher()

    @dispatcher.register(
        name="calculator",
        description="Add two numbers together",
        parameters={
            "type": "object",
            "properties": {
                "a": {"type": "integer"},
                "b": {"type": "integer"},
            },
            "required": ["a", "b"],
        },
    )
    def add(a: int, b: int) -> int:
        return a + b

    assert "calculator" in dispatcher.list_tool_names()
    result = dispatcher.dispatch("calculator", {"a": 10, "b": 20})
    assert result.success
    assert result.output == "30"


def test_tool_not_found_safety():
    dispatcher = ToolDispatcher()
    result = dispatcher.dispatch("non_existent_tool", {})
    assert not result.success
    assert "Error: Tool 'non_existent_tool' not found" in result.output


def test_tool_exception_safety():
    dispatcher = ToolDispatcher()

    @dispatcher.register(name="crash_tool", description="A tool that throws an exception")
    def crash():
        raise ValueError("Invalid database state")

    result = dispatcher.dispatch("crash_tool", {})
    assert not result.success
    assert "executing tool 'crash_tool'" in result.output
    assert "ValueError" in result.output


def test_openai_tools_schema_generation():
    dispatcher = ToolDispatcher()

    @dispatcher.register(
        name="lookup_symbol",
        description="Search symbol in code",
        parameters={"type": "object", "properties": {"symbol": {"type": "string"}}},
    )
    def lookup(symbol: str) -> str:
        return f"Found {symbol}"

    schema = dispatcher.to_openai_tools()
    assert len(schema) == 1
    assert schema[0]["function"]["name"] == "lookup_symbol"
