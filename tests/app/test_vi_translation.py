"""Language conversion is separate from analysis and cannot add/remove findings."""

import json

import pytest

from agent.config import AgentConfig
from agent.state import TokenUsage
from agent.translation import translate_findings


def test_translation_sends_only_existing_prose_and_counts_usage(monkeypatch):
    requests = []
    def provider(config, messages):
        requests.append(messages)
        return json.dumps({'translations':[{'index':0,'description':'Thiếu kiểm tra dữ liệu','suggested_fix':'Kiểm tra dữ liệu đầu vào'}]}), TokenUsage(prompt_tokens=10,completion_tokens=5)
    monkeypatch.setattr('agent.translation.call_provider', provider)
    result = translate_findings(AgentConfig(api_key=''), [{'description':'Missing validation','suggested_fix':'Validate the input','file_path':'private.py','citations':[{'url':'private-source'}]}])
    assert result['token_usage']['total_tokens'] == 15
    assert 'private.py' not in requests[0][1]['content'] and 'private-source' not in requests[0][1]['content']
    assert result['translations'][0]['description'] == 'Thiếu kiểm tra dữ liệu'


def test_empty_review_does_not_call_translation_provider(monkeypatch):
    monkeypatch.setattr('agent.translation.call_provider', lambda *args: pytest.fail('No model needed'))
    assert translate_findings(AgentConfig(api_key=''), [])['translations'] == []


def test_translation_rejects_changed_finding_count(monkeypatch):
    monkeypatch.setattr('agent.translation.call_provider', lambda *args: ('{"translations":[]}', TokenUsage()))
    with pytest.raises(ValueError):
        translate_findings(AgentConfig(api_key=''), [{'description':'Existing issue','suggested_fix':''}])


def test_secret_configuration_is_not_exposed_in_traceback_repr():
    from backend.core.config import BackendSettings
    assert 'FAKE_TEST_MODEL_CREDENTIAL' not in repr(AgentConfig(api_key='FAKE_TEST_MODEL_CREDENTIAL'))
    assert 'FAKE_TEST_GITHUB_CREDENTIAL' not in repr(BackendSettings(github_token='FAKE_TEST_GITHUB_CREDENTIAL'))
