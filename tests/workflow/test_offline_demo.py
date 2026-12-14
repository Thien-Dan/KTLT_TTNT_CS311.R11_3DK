"""D2: real graph/RAG/SQLite/HITL with only the LLM response scripted offline."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent.config import AgentConfig
from agent.workflow import ReviewWorkflow
from evals.phase2_cases import (
    HUMAN_EDIT,
    OfflineDemoLLM,
    file_patches,
    load_cases,
    validate_findings,
)
from evals.phase2_demo import run_case


@pytest.mark.parametrize("case_id", ["security", "large-pr", "style"])
def test_offline_case_runs_to_expected_report(tmp_path, case_id):
    result = run_case(case_id, mode="offline", output_dir=tmp_path)
    assert result["passed"], result["errors"]
    assert result["usage_kind"] == "estimated_mock"
    assert (tmp_path / case_id / "report.md").is_file()
    if case_id == "security":
        assert len(result["result"]["issues"]) == 2
        assert result["result"]["verdict"] == "changes_requested"
    elif case_id == "style":
        assert HUMAN_EDIT in result["result"]["report"]
    else:
        paused = json.loads((tmp_path / case_id / "pause.json").read_text(encoding="utf-8"))
        assert len(paused["completed_files"]) == 4 and paused["issues"]
        assert result["statistics"]["files"] == 8
        assert result["statistics"]["diff_lines"] > 800
        assert result["statistics"]["compression_reduction_estimate"] >= 0.3
        assert set(result["analysis_calls"].values()) == {1}


def test_cli_large_pr_resumes_in_a_new_process(tmp_path):
    root = Path(__file__).resolve().parents[2]
    command = [sys.executable, "-m", "evals.phase2_demo", "--case", "large-pr",
               "--mode", "offline", "--output-dir", str(tmp_path)]
    env = dict(os.environ, LITELLM_LOCAL_MODEL_COST_MAP="True")
    first = subprocess.run([*command, "--stop-after-pause"], cwd=root, env=env,
                           capture_output=True, text=True, timeout=60, check=False)
    assert first.returncode == 0, first.stderr
    assert json.loads(first.stdout)["cases"][0]["pause_verified"]
    second = subprocess.run([*command, "--resume"], cwd=root, env=env,
                            capture_output=True, text=True, timeout=60, check=False)
    assert second.returncode == 0, second.stdout + second.stderr
    final = json.loads(second.stdout)["cases"][0]
    assert final["passed"] and len(final["result"]["completed_files"]) == 8
    assert set(final["analysis_calls"].values()) == {1}


def test_patch_fixtures_are_valid_unified_diffs():
    root = Path(__file__).resolve().parents[2]
    for case in load_cases().values():
        result = subprocess.run(["git", "apply", "--numstat", "-"], input=case.patch,
                                cwd=root, capture_output=True, text=True, check=False)
        assert result.returncode == 0, result.stderr
        assert len(result.stdout.splitlines()) == len(file_patches(case.patch))


def test_offline_llm_refuses_arbitrary_or_modified_code(tmp_path):
    from langgraph.checkpoint.memory import InMemorySaver
    case = load_cases()["security"]
    workflow = ReviewWorkflow(config=AgentConfig(api_key="", log_dir=str(tmp_path), console_log=False),
                              llm_engine=OfflineDemoLLM(), checkpointer=InMemorySaver())
    result = workflow.start(case.patch.replace("return cursor.fetchone()", "return None"),
                            require_human_review=False)
    assert result.status == "failed" and result.verdict == "error"


def test_resume_cannot_switch_mock_to_live(tmp_path):
    run_case("large-pr", mode="offline", output_dir=tmp_path, stop_after_pause=True)
    with pytest.raises(ValueError, match="original mode"):
        run_case("large-pr", mode="live", output_dir=tmp_path, resume=True,
                 config=AgentConfig(api_key="synthetic-config-for-validation-only"))


def test_case_validation_rejects_correct_rule_at_wrong_location():
    case = load_cases()["security"]
    issues = [{"file_path": row["file"], "severity": row["severity"], "line_number": 999,
               "citations": [{"rule_id": row["rule"]}]} for row in case.expected]
    assert any("line number" in error for error in validate_findings(case, issues))
