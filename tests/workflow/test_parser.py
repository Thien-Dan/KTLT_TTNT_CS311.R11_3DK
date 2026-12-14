"""Unit tests for ReActParser."""

from agent.parser import ReActParser


def test_parse_json_codeblock_action():
    raw_response = """
Here is my decision:
```json
{
  "thought": "I should read the diff to inspect changes",
  "action": "git_diff_extractor",
  "action_input": {"path": "src/api.py"}
}
```
"""
    action = ReActParser.parse(raw_response)
    assert not action.is_final
    assert action.thought == "I should read the diff to inspect changes"
    assert action.tool_name == "git_diff_extractor"
    assert action.tool_args == {"path": "src/api.py"}


def test_parse_json_final_answer():
    raw_response = """
```json
{
  "thought": "I have reviewed all lines. Code has SQL injection.",
  "final_answer": "## Code Review Summary\nFound SQL injection on line 42."
}
```
"""
    action = ReActParser.parse(raw_response)
    assert action.is_final
    assert "SQL injection on line 42" in action.final_answer


def test_parse_react_plain_text():
    raw_response = """
Thought: Let's check the static analysis linter.
Action: static_analysis_tool
Action Input: {"linter": "ruff"}
"""
    action = ReActParser.parse(raw_response)
    assert not action.is_final
    assert action.tool_name == "static_analysis_tool"
    assert action.tool_args == {"linter": "ruff"}


def test_parse_react_text_final_answer():
    raw_response = """
Thought: Analysis is complete.
Final Answer: All code conventions look clean and tests pass!
"""
    action = ReActParser.parse(raw_response)
    assert action.is_final
    assert "All code conventions look clean" in action.final_answer
