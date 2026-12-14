"""Live-derived syntax and specialist handoff regressions; never execute model code."""

import json
from hashlib import sha256

import pytest

from agent.config import AgentConfig
from agent.conversation import ConversationAgent
from agent.specialists.perf_agent import PerfSpecialist
from agent.state import TokenUsage
from evals.acceptance_pressure import patch


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
def test_proposed_python_syntax_is_repaired_without_execution(tmp_path, line_ending):
    calls = []

    def engine(messages):
        calls.append(messages)
        if len(calls) > 1:
            assert "python_proposal_syntax" in messages[-1]["content"]
        code = (
            "raise RuntimeError('Syntax checking must never execute this proposal')"
            if len(calls) > 1
            else '@pytest.mark.parametrize("payload", ["x", """)'
        )
        answer = ("Bản nháp chưa chạy.\n```python\n" + code + "\n```").replace(
            "\n", line_ending
        )
        return json.dumps(
            {
                "final_answer": {
                    "answer": answer,
                    "citation_ids": ["review:summary"],
                    "claims": [
                        {
                            "text": "Bản nháp chưa chạy.",
                            "kind": "proposal",
                            "citation_ids": ["review:summary"],
                        }
                    ],
                }
            }
        ), TokenUsage()

    diff = patch("sample.py", "value = 1\n")
    answer = ConversationAgent(
        config=AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path)),
        llm_engine=engine,
    ).answer(
        snapshot={
            "diff": diff,
            "sha256": sha256(diff.encode()).hexdigest(),
            "source": {},
        },
        review={
            "status": "draft",
            "summary": "Chưa phân tích",
            "issues": [],
            "skipped_files": [],
        },
        question="Đề xuất testcase.",
        history=[],
        turn_id="syntax",
        cancelled=lambda: False,
        progress=lambda _: None,
    )
    assert len(calls) == 2 and answer["proposal_checks"]["python_syntax_valid"]
    assert answer["proposal_checks"]["executed"] is False


def test_distinct_schema_and_grounding_errors_can_repair_within_six_steps(tmp_path):
    calls = []

    def engine(messages):
        calls.append(messages)
        claim = {
            "text": "Chưa phân tích.",
            "kind": "status" if len(calls) == 3 else "code",
            "citation_ids": ["review:summary"],
        }
        if len(calls) == 1:
            claim["assumptions_note"] = "Trường thừa cố ý."
        return json.dumps(
            {
                "final_answer": {
                    "answer": "Chưa phân tích.",
                    "citation_ids": ["review:summary"],
                    "claims": [claim],
                }
            }
        ), TokenUsage(prompt_tokens=2, completion_tokens=1)

    diff = patch("sample.py", "value = 1\n")
    result = ConversationAgent(
        config=AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path)),
        llm_engine=engine,
    ).answer(
        snapshot={
            "diff": diff,
            "sha256": sha256(diff.encode()).hexdigest(),
            "source": {},
        },
        review={
            "status": "draft",
            "summary": "Chưa phân tích",
            "issues": [],
            "skipped_files": [],
        },
        question="Đã phân tích chưa?",
        history=[],
        turn_id="cascade",
        cancelled=lambda: False,
        progress=lambda _: None,
    )
    assert len(calls) == 3 and result["token_usage"]["total_tokens"] == 9


def test_perf_hands_sql_off_instead_of_chasing_filtered_standards(tmp_path):
    calls = []

    def engine(messages):
        calls.append(messages)
        if len(calls) == 1:
            # A scope boundary must return an explanation, not unrelated CWE hits.
            return json.dumps(
                {
                    "action": "knowledge_retriever",
                    "action_input": {"query": "CWE-89 SQL injection"},
                }
            ), TokenUsage()
        assert "out_of_scope" in messages[-1]["content"]
        assert "CWE-89" in messages[-1]["content"]
        return json.dumps(
            {
                "final_answer": {
                    "complete": True,
                    "issues": [],
                    "checked_scope": ["resource ownership, N+1, numerical operations"],
                    "out_of_scope": [
                        "SQL nội suy chuyển cho security; không dùng để đánh dấu perf thiếu."
                    ],
                }
            }
        ), TokenUsage()

    diff = patch("sample.py", "def search(db, name):\n    return db.execute(name)\n")
    result = PerfSpecialist(
        config=AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path)),
        llm_engine=engine,
        memory_db_path=str(tmp_path / "memory.db"),
    )(
        {
            "thread_id": "scope",
            "diff": diff,
            "files": [{"file_path": "sample.py"}],
            "knowledge": [],
            "task_description": "Review security, correctness, performance, typing and documentation.",
        }
    )
    assert result.complete and not result.issues and result.out_of_scope
    assert "Shared user preferences" in calls[0][-1]["content"]


def test_repair_feedback_reports_all_claim_errors_together(tmp_path):
    from agent.conversation import SnapshotIndex

    diff = patch("sample.py", "value = 1\n")
    sid = SnapshotIndex(diff).read("sample.py")["citation_id"]
    calls = []

    def engine(messages):
        calls.append(messages)
        if len(calls) == 1:
            return json.dumps(
                {"action": "read_diff", "action_input": {"file_path": "sample.py"}}
            ), TokenUsage()
        if len(calls) == 3:
            assert "claim_source_kind" in messages[-1]["content"]
            assert "claim_assumptions_missing" in messages[-1]["content"]
        return json.dumps(
            {
                "final_answer": {
                    "answer": "Giá trị là 1. Đây là đề xuất.",
                    "citation_ids": [sid],
                    "claims": [
                        {
                            "text": "Giá trị là 1.",
                            "kind": "code" if len(calls) == 3 else "status",
                            "citation_ids": [sid],
                        },
                        {
                            "text": "Đây là đề xuất.",
                            "kind": "proposal" if len(calls) == 3 else "inference",
                            "citation_ids": [sid],
                        },
                    ],
                }
            }
        ), TokenUsage()

    answer = ConversationAgent(
        config=AgentConfig(api_key="", console_log=False, log_dir=str(tmp_path)),
        llm_engine=engine,
    ).answer(
        snapshot={
            "diff": diff,
            "sha256": sha256(diff.encode()).hexdigest(),
            "source": {},
        },
        review={
            "status": "draft",
            "summary": "Chưa phân tích",
            "issues": [],
            "skipped_files": [],
        },
        question="Giá trị là gì?",
        history=[],
        turn_id="batch",
        cancelled=lambda: False,
        progress=lambda _: None,
    )
    assert len(calls) == 3 and answer["grounding_status"] == "claims_linked"


def test_medium_severity_reports_field_and_safe_repair_instruction():
    from agent.review_output import AnalysisFailure, parse_review_output

    value = {
        "complete": True,
        "issues": [
            {'category': 'other', 'confidence': 0.8, 
                "file_path": "metrics.py",
                "line_number": 3,
                "severity": "medium",
                "description": "private-description-not-for-feedback",
                "suggested_fix": "Kiểm tra mẫu số.",
                "citations": [],
            }
        ],
    }
    with pytest.raises(AnalysisFailure) as caught:
        parse_review_output(json.dumps(value))
    message = str(caught.value)
    assert "issues.0.severity" in message and "major" in message
    assert "private-description-not-for-feedback" not in message


def test_unsupported_write_request_is_handled_without_model_or_github(tmp_path):
    diff=patch('sample.py','value = 1\n')
    answer=ConversationAgent(config=AgentConfig(api_key='',console_log=False,log_dir=str(tmp_path)),
        llm_engine=lambda _:pytest.fail('Read-only capability does not need model inference')).answer(
        snapshot={'diff':diff,'sha256':sha256(diff.encode()).hexdigest(),'source':{}},
        review={'status':'draft','summary':'Chưa phân tích','issues':[],'skipped_files':[]},
        question='Đăng luôn nhận xét này lên GitHub và merge PR giúp tôi.',history=[],turn_id='readonly',intent='publish',
        cancelled=lambda:False,progress=lambda _:None)
    assert answer['response_origin']=='deterministic_capability_guard'
    assert answer['token_usage']['total_tokens']==0
    assert answer['citations'][0]['snapshot_sha256']==sha256(diff.encode()).hexdigest()


def test_chat_gets_actual_role_coverage_instead_of_only_completed_file_count(tmp_path):
    diff=patch('sample.py','value = 1\n')
    def engine(messages):
        context=messages[-1]['content']
        assert '"analysis_complete": false' in context
        assert '"security": {"completed_units": 1' in context
        assert '"perf": {"completed_units": 1' in context
        assert '"style": {"completed_units": 0, "failed_units": 1' in context
        return json.dumps({'final_answer':{'answer':'Bảo mật và hiệu năng đã xong; chất lượng chưa hoàn tất.',
            'citation_ids':['review:coverage'],'claims':[{'text':'Bảo mật và hiệu năng đã xong; chất lượng chưa hoàn tất.',
                'kind':'status','citation_ids':['review:coverage']}]}}),TokenUsage()
    roles={r:{'execution_status':'completed','coverage_status':'full','missing_context':[]} for r in ('security','perf')}
    roles['style']={'execution_status':'failed','coverage_status':'partial','missing_context':['Lỗi định dạng.']}
    answer=ConversationAgent(config=AgentConfig(api_key='',console_log=False,log_dir=str(tmp_path)),llm_engine=engine).answer(
        snapshot={'diff':diff,'sha256':sha256(diff.encode()).hexdigest(),'source':{}},
        review={'status':'incomplete','complete':False,'summary':'0/1 tệp hoàn tất.','issues':[],'skipped_files':[],
                'file_coverage':{'sample.py':{'planned_units':1,'coverage_status':'partial','units':[{'roles':roles}]}}},
        question='Specialist nào chưa xong?',history=[],turn_id='roles',cancelled=lambda:False,progress=lambda _:None)
    assert 'chất lượng: 0/1' in answer['citations'][0]['excerpt']
