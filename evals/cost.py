"""Record what every live model call used, including failed calls, and cap the total cost."""

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from agent.compressor import estimate_tokens

PRICING = Path(__file__).with_name("pricing.yaml")
TOKEN_FIELDS = ("prompt_tokens", "cached_tokens", "completion_tokens", "reasoning_tokens")


def load_prices(model: str) -> dict[str, float]:
    prices = yaml.safe_load(PRICING.read_text(encoding="utf-8"))
    if model not in prices:
        raise ValueError(f"No price for {model}; add it to {PRICING.name}")
    return prices[model]


def _detail(usage: Any, group: str, name: str) -> int:
    return getattr(getattr(usage, group, None), name, None) or 0


class Meter:
    """Stand-in for litellm.completion that records each call without changing it."""

    def __init__(self, completion: Callable[..., Any], prices: dict[str, float]) -> None:
        self.completion = completion
        self.prices = prices
        self.calls: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def __call__(self, **kwargs: Any) -> Any:
        # The provider may still bill a failed call, so it counts as if it used its whole output limit.
        call: dict[str, Any] = dict.fromkeys(TOKEN_FIELDS, 0) | {
            "prompt_tokens": estimate_tokens(json.dumps({key: kwargs[key] for key in ('messages', 'tools', 'tool_choice', 'response_format') if key in kwargs}, ensure_ascii=False)),
            "completion_tokens": kwargs["max_tokens"],
        }
        try:
            response = self.completion(**kwargs)
            usage = getattr(response, "usage", None)
            call |= {"served_model": getattr(response, "model", None),
                     "finish_reason": response.choices[0].finish_reason, "usage_known": usage is not None}
            if usage is not None:
                call |= {"prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
                         "cached_tokens": _detail(usage, "prompt_tokens_details", "cached_tokens"),
                         "reasoning_tokens": _detail(usage, "completion_tokens_details", "reasoning_tokens")}
            return response
        except Exception as exc:
            call["error"] = type(exc).__name__  # Provider messages may contain request data.
            raise
        finally:
            with self.lock:
                self.calls.append(call)

    def cost(self, calls: list[dict[str, Any]] | None = None) -> float:
        """Return the highest possible cost in USD."""
        return sum(call["prompt_tokens"] * self.prices["input"] + call["completion_tokens"] * self.prices["output"]
                   for call in (self.calls if calls is None else calls)) / 1_000_000

    def review_limit(self, max_review_tokens: int) -> float:
        """Return the cost in USD of a review that spends its whole token budget on output."""
        return max_review_tokens * max(self.prices.values()) / 1_000_000

    def summary(self, start: int = 0) -> dict[str, Any]:
        """Summarise the calls made since `start`."""
        calls = self.calls[start:]
        return {
            "calls": len(calls),
            "failed_calls": sum("error" in call for call in calls),
            "unknown_usage_calls": sum(not call.get("usage_known") for call in calls),
            "truncated_calls": sum(call.get("finish_reason") == "length" for call in calls),
            "served_models": sorted({call["served_model"] for call in calls if call.get("served_model")}),
            **{name: sum(call[name] for call in calls) for name in TOKEN_FIELDS},
            "max_cost_usd": round(self.cost(calls), 6),
        }
