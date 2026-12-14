"""Structured ReAct decisions with a bounded adapter for recorded legacy responses."""

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent.structured_output import load_json


class AgentAction(BaseModel):
    thought: str = ''
    tool_name: str | None = None
    tool_args: dict[str, Any] = Field(default_factory=dict)
    is_final: bool = False
    final_answer: str | None = None
    parse_error: str | None = None


class ActionEnvelope(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    thought: str = ''
    action: str | None = None
    action_input: dict[str, Any] = Field(default_factory=dict)
    arguments: dict[str, Any] | None = None
    final_answer: dict[str, Any] | str | None = None


class ReActParser:
    @staticmethod
    def _invalid(text):
        return AgentAction(is_final=True, final_answer=text, parse_error='Cần JSON quyết định hợp lệ.')

    @classmethod
    def _action(cls, thought, name, arguments):
        if not isinstance(name, str) or not name.strip() or not isinstance(arguments, dict):
            return cls._invalid('')
        if name.strip().casefold() == 'final_answer':
            return AgentAction(thought=thought, is_final=True, final_answer=json.dumps(arguments, ensure_ascii=False))
        return AgentAction(thought=thought, tool_name=name.strip(), tool_args=arguments)

    @classmethod
    def parse_from_response(cls, response):
        if hasattr(response, 'choices') and response.choices:
            response = response.choices[0].message
        calls = getattr(response, 'tool_calls', None)
        if calls:
            if len(calls) != 1:
                return cls._invalid('Chỉ thực hiện một công cụ mỗi bước.')
            call = calls[0]
            if isinstance(call, dict):
                return cls._action(getattr(response, 'content', '') or '', call.get('name'), call.get('args'))
            function = getattr(call, 'function', call)
            try:
                arguments = getattr(function, 'arguments', '{}')
                arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
            except (ValueError, TypeError):
                return cls._invalid('Tham số công cụ không phải JSON.')
            return cls._action(getattr(response, 'content', '') or '', getattr(function, 'name', ''), arguments)
        return cls.parse(getattr(response, 'content', response) or '')

    @classmethod
    def parse(cls, text):
        if not isinstance(text, str) or not text.strip():
            return cls._invalid('')
        try:
            data = load_json(text)
        except (ValueError, TypeError):
            return cls._legacy(text)
        return cls._from_dict(data, text)

    @classmethod
    def _from_dict(cls, data, raw_text):
        if not isinstance(data, dict):
            return cls._invalid(raw_text)
        # Bare structured findings still pass the domain validator in the agent loop.
        if 'issues' in data or 'answer' in data:
            return AgentAction(is_final=True, final_answer=json.dumps(data, ensure_ascii=False))
        try:
            envelope = ActionEnvelope.model_validate(data)
        except ValidationError:
            return cls._invalid(raw_text)
        if envelope.final_answer is not None and envelope.action:
            return cls._invalid(raw_text)
        if envelope.final_answer is not None:
            answer = envelope.final_answer
            return AgentAction(thought=envelope.thought, is_final=True,
                               final_answer=json.dumps(answer, ensure_ascii=False) if isinstance(answer, dict) else answer)
        if envelope.action:
            return cls._action(envelope.thought, envelope.action, envelope.arguments or envelope.action_input)
        return cls._invalid(raw_text)

    @classmethod
    def _legacy(cls, text):
        # shortcut: exact line labels keep old fixtures/history readable; live prompts require JSON.
        fields = {}
        current = None
        for line in text.splitlines():
            label, separator, value = line.partition(':')
            label = label.strip().strip('*_').strip().casefold()
            if separator and label in {'thought', 'action', 'action input', 'final answer'}:
                current = label
                fields[current] = value.strip()
            elif current:
                fields[current] += '\n' + line
        if 'final answer' in fields:
            return AgentAction(thought=fields.get('thought', ''), is_final=True, final_answer=fields['final answer'].strip())
        if 'action' in fields:
            try:
                arguments = json.loads(fields.get('action input', '{}'))
            except (ValueError, TypeError):
                return cls._invalid(text)
            return cls._action(fields.get('thought', ''), fields['action'].strip('`*\" '), arguments)
        return cls._invalid(text)

    @staticmethod
    def _extract_first_json_object(text):
        start = text.find('{')
        if start < 0:
            return None
        try:
            _, length = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            return None
        return text[start:start + length]
