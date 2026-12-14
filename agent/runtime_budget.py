"""Shared call/token budgets; checks happen before every provider/tool step."""

import json
import threading
import time

from agent.compressor import estimate_tokens
from agent.review_output import AnalysisFailure


class ProcessingPaused(ConnectionError):
    """Pause before new work; the current graph unit remains resumable."""


class RuntimeBudget:
    def __init__(self, config, *, used_calls=0, used_tokens=0, cancelled=None, pause_on_cancel=False, used_seconds=0):
        self.config, self.calls, self.tokens = config, used_calls, used_tokens
        self.cancelled = cancelled or (lambda: False)
        self.pause_on_cancel = pause_on_cancel
        self.used_seconds = used_seconds
        self.reserved = 0
        self.started = time.monotonic()
        self.lock = threading.RLock()

    def check(self):
        if self.cancelled():
            if self.pause_on_cancel:
                raise ProcessingPaused("Đã tạm dừng trước bước xử lý tiếp theo.")
            raise AnalysisFailure("cancelled", "Đã dừng tác vụ theo yêu cầu.")
        if self.used_seconds + time.monotonic() - self.started > self.config.max_processing_seconds:
            raise AnalysisFailure("review_budget_exceeded", "Đã hết thời gian xử lý; kết quả hiện có được giữ lại.")

    def turns(self, jobs, future_units):
        """Soft allocation between rounds. invoke still reserves the actual prompt atomically."""
        with self.lock:
            calls = self.config.max_review_model_calls - self.calls
            average = max(1, self.tokens // max(1, self.calls))
            affordable = (self.config.max_review_tokens - self.tokens - self.reserved) // average
            share = (min(calls, affordable) - future_units) // max(1, jobs)
            return max(1, min(self.config.max_iterations, share - 1 if share > 2 else share))

    def invoke(self, engine, messages, *, completion_limit=None, overhead_tokens=0):
        estimate = estimate_tokens(json.dumps(messages, ensure_ascii=False)) + overhead_tokens
        reservation = estimate + (self.config.max_completion_tokens if completion_limit is None else completion_limit)
        with self.lock:
            self.check()
            if self.calls >= self.config.max_review_model_calls:
                raise AnalysisFailure("review_budget_exceeded",
                                      f"Đã hết ngân sách gọi mô hình ({self.calls}/{self.config.max_review_model_calls} lượt).")
            if self.tokens + self.reserved + reservation > self.config.max_review_tokens:
                raise AnalysisFailure("review_budget_exceeded",
                                      "Ngân sách token còn lại không đủ cho prompt và phần trả lời dự phòng; kết quả hiện có được giữ lại.")
            self.calls += 1
            self.reserved += reservation
        result = None
        try:
            result = engine(messages)
            return result
        except AnalysisFailure as exc:
            with self.lock:
                self.tokens += exc.token_usage.total_tokens
            raise
        finally:
            with self.lock:
                self.reserved -= reservation
                if result is not None:
                    self.tokens += result[1].total_tokens
