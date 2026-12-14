"""Unit tests for AgentLogger, secret redaction, and benchmark trace analyzer."""

from pathlib import Path

from agent.logger import AgentLogger, LogEventType
from agent.state import ReviewIssue, ReviewResult, StepLog


def test_agent_logger_jsonl_output(tmp_path: Path):
    logger = AgentLogger(log_dir=str(tmp_path), console_enabled=False, session_id="test_sess_01")
    
    logger.log_session_start(task_id="PR-102", task_description="Review SQL safety")
    step1 = StepLog(
        step_number=1,
        thought="Inspecting diff file.",
        action="git_diff_extractor",
        action_input={"file": "auth.py"},
        observation="diff --git a/auth.py b/auth.py",
        duration_ms=45.2,
    )
    logger.log_step(step1)
    
    jsonl_file = tmp_path / "test_sess_01.jsonl"
    assert jsonl_file.exists()
    
    records = AgentLogger.load_trace(str(jsonl_file))
    assert len(records) == 2
    assert records[0]["type"] == LogEventType.SESSION_START.value
    assert records[1]["type"] == LogEventType.STEP.value
    assert records[1]["step_number"] == 1
    assert records[1]["thought"] == "Inspecting diff file."
    assert records[1]["action"] == "git_diff_extractor"


def test_agent_logger_secret_redaction(tmp_path: Path):
    logger = AgentLogger(log_dir=str(tmp_path), console_enabled=False, session_id="test_sec_redact")
    
    leaked_token = "ghp_123456789012345678901234567890123456"
    step = StepLog(
        step_number=1,
        thought=f"Found leaked token: {leaked_token}",
        action="grep_search",
        action_input={"query": leaked_token},
        observation=f"Matched: export TOKEN={leaked_token}",
        duration_ms=10.0,
    )
    logger.log_step(step)
    
    jsonl_file = tmp_path / "test_sec_redact.jsonl"
    with open(jsonl_file, "r", encoding="utf-8") as f:
        content = f.read()
    
    assert leaked_token not in content
    assert "[REDACTED_SECRET]" in content


def test_agent_logger_structured_issues_and_metrics(tmp_path: Path):
    logger = AgentLogger(log_dir=str(tmp_path), console_enabled=False, session_id="test_metrics")
    
    # Step 1
    logger.log_step(
        StepLog(step_number=1, thought="Check linter", action="static_analysis", action_input={}, observation="Ruff ok", duration_ms=12.0)
    )
    # Step 2
    logger.log_step(
        StepLog(step_number=2, thought="Check diff", action="git_diff_extractor", action_input={}, observation="+ select * from users", duration_ms=20.0)
    )
    # Final Review with structured issues
    issues = [
        ReviewIssue(confidence=0.8, file_path="db.py", line_number=45, severity="critical", category="security", description="SQL Injection vulnerability")
    ]
    logger.log_final_review(
        final_answer="Critical security issue detected.",
        review_result=ReviewResult(summary="Found SQL injection", issues=issues, raw_markdown="Critical security issue detected.", total_steps=2),
    )
    
    jsonl_file = str(tmp_path / "test_metrics.jsonl")
    metrics = AgentLogger.summarize_session_metrics(jsonl_file)
    assert metrics["total_steps"] == 2
    assert "static_analysis" in metrics["tools_called"]
    assert "git_diff_extractor" in metrics["tools_called"]
    assert not metrics["guardrail_triggered"]
    assert metrics["has_final_answer"]


def test_agent_logger_granular_event_callbacks(tmp_path: Path):
    logger = AgentLogger(log_dir=str(tmp_path), console_enabled=False)
    events = []

    def on_event(event_type: LogEventType, payload: dict):
        events.append((event_type, payload))

    logger.register_event_callback(on_event)

    logger.log_session_start(task_id="t1", task_description="desc")
    logger.log_guardrail_stop(reason="Max iterations reached", max_iterations=6, current_iteration=6)

    assert len(events) == 2
    assert events[0][0] == LogEventType.SESSION_START
    assert events[1][0] == LogEventType.GUARDRAIL_STOP
    assert events[1][1]["max_iterations"] == 6
