"""Live runs record every call, estimate cost on the high side, and send the chosen thinking mode."""

import json
import sys
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent.config import AgentConfig
from agent.loop import call_provider
from agent.specialist_cache import SpecialistCache
from evals import run
from evals.cost import Meter, load_prices

PRICES = {"input": 1.0, "output": 2.0}
MESSAGES = [{"role": "user", "content": "x" * 350}]


def response(finish_reason="stop", usage=True):
    details = SimpleNamespace(cached_tokens=30, reasoning_tokens=5)
    return SimpleNamespace(
        model="served-model",
        choices=[SimpleNamespace(finish_reason=finish_reason, message=SimpleNamespace(content="ok"))],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20, prompt_tokens_details=details,
                              completion_tokens_details=details) if usage else None)


def test_meter_records_usage_truncation_and_served_model():
    meter = Meter(lambda **_: response("length"), PRICES)
    assert meter(messages=MESSAGES, max_tokens=50).model == "served-model"
    summary = meter.summary()
    assert summary["prompt_tokens"] == 100 and summary["completion_tokens"] == 20
    assert summary["cached_tokens"] == 30 and summary["reasoning_tokens"] == 5
    assert summary["truncated_calls"] == 1 and summary["served_models"] == ["served-model"]
    # Cached tokens are still charged at the full input price.
    assert summary["max_cost_usd"] == pytest.approx((100 * 1 + 20 * 2) / 1_000_000)
    assert meter.summary(start=1)["calls"] == 0


def test_failed_or_unreported_calls_use_the_whole_output_limit():
    def fail(**_):
        raise TimeoutError("request data")

    meter = Meter(fail, PRICES)
    with pytest.raises(TimeoutError):
        meter(messages=MESSAGES, max_tokens=50)
    assert meter.calls[0]["error"] == "TimeoutError" and "request data" not in json.dumps(meter.calls)
    meter.completion = lambda **_: response(usage=False)
    meter(messages=MESSAGES, max_tokens=50)
    summary = meter.summary()
    assert (summary["failed_calls"], summary["unknown_usage_calls"]) == (1, 2)
    assert summary["completion_tokens"] == 100 and summary["prompt_tokens"] >= 200


def test_prices_exist_for_the_default_model_only_if_listed():
    assert load_prices("deepseek-v4-flash") == load_prices("deepseek-flash")
    with pytest.raises(ValueError, match="No price"):
        load_prices("unknown-model")


def test_thinking_mode_is_sent_and_changes_the_cache_key(monkeypatch):
    sent = {}
    monkeypatch.setattr("agent.loop.litellm.completion", lambda **kwargs: sent.update(kwargs) or response())
    config = replace(AgentConfig(), model="deepseek-v4-flash", thinking="disabled")
    call_provider(config, MESSAGES)
    assert sent["model"] == "deepseek/deepseek-v4-flash" and sent["thinking"] == {"type": "disabled"}
    enabled = replace(config, thinking="enabled")
    assert SpecialistCache.key({}, config, "corpus") != SpecialistCache.key({}, enabled, "corpus")


def run_live(monkeypatch, tmp_path, max_cost):
    """Run main() in live mode. Every review costs $0.40, and a review can cost up to $0.48."""
    def review(pr, directory, config, engines, architecture):
        run.litellm.completion(messages=MESSAGES, max_tokens=50)
        return {"id": pr.id, "status": "completed", "issues": []}

    monkeypatch.setattr(run, "AgentConfig", lambda: replace(
        AgentConfig(), api_key="test-key", model="deepseek-v4-flash", max_review_tokens=400_000))
    monkeypatch.setattr(run, "fetch_target", lambda path: path)
    monkeypatch.setattr(run, "build_pr", lambda pr_id, *_: SimpleNamespace(id=pr_id))
    monkeypatch.setattr(run, "review_pr", review)
    monkeypatch.setattr(run.litellm, "completion", lambda **_: SimpleNamespace(
        model="served", choices=[SimpleNamespace(finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=0, completion_tokens=333_334)))
    monkeypatch.setattr(sys, "argv", ["run", "--case", "PR01", "PR02", "PR03", "--mode", "live",
                                      "--output", str(tmp_path), *max_cost])
    run.main()
    return json.loads(next(tmp_path.glob("*/results.json")).read_text(encoding="utf-8"))


def test_live_run_stops_before_a_review_could_pass_the_cost_limit(monkeypatch, tmp_path):
    original = run.litellm.completion
    report = run_live(monkeypatch, tmp_path, ["--max-cost", "1"])
    # After two reviews, $0.80 is spent, and a third could cost up to $0.48.
    assert [review["id"] for review in report["reviews"]] == ["PR01", "PR02"]
    assert report["not_reviewed"] == ["PR03"]
    assert report["reviews"][0]["usage"]["max_cost_usd"] == pytest.approx(0.4, abs=1e-5)
    assert report["architecture"] == "multi"
    assert report["usage"]["calls"] == 2 and "test-key" not in json.dumps(report)
    monkeypatch.undo()
    assert run.litellm.completion is original


def test_live_run_requires_a_cost_limit(monkeypatch, tmp_path):
    with pytest.raises(SystemExit):
        run_live(monkeypatch, tmp_path, [])
    assert not list(tmp_path.iterdir())
