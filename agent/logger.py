"""Standardized Step Logger and JSONL Trace Exporter for Code Review Agent.
Features:
1. Rich colored terminal UI (Thought, Action, Observation, Final Review, Guardrails).
2. Streaming JSONL trace persistence per session with token tracking.
3. Granular Event Callbacks (on_thought, on_action, on_observation, on_complete) for UI streaming (Member C).
4. Trace Reader & Inspector utilities for Benchmark Evaluation (Member D).
5. Automatic Secret Redaction to prevent token leaks in log files.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from agent.redaction import SECRET
from agent.state import ReviewResult, StepLog, TokenUsage


class LogEventType(str, Enum):
    """Event types emitted during Agent lifecycle."""
    SESSION_START = "session_start"
    STEP = "step"
    THOUGHT = "thought"
    ACTION = "action"
    OBSERVATION = "observation"
    GUARDRAIL_STOP = "guardrail_stop"
    FINAL_ANSWER = "final_answer"
    ERROR = "error"
    NODE = "node"
    ARBITRATION = "arbitration"


class AgentLogger:
    """Enterprise-grade Logger and Telemetry Engine for Code Review Agent."""

    SECRET_PATTERN = SECRET

    def __init__(
        self,
        log_dir: str = "logs",
        console_enabled: bool = True,
        session_id: str | None = None,
        redact_secrets: bool = True,
    ) -> None:
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.console_enabled = console_enabled
        self.redact_secrets = redact_secrets
        self.console = Console()

        timestamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        self.session_id = session_id or f"session_{timestamp}"
        self.jsonl_path = self.log_dir / f"{self.session_id}.jsonl"

        # Subscribers
        self._step_callbacks: list[Callable[[StepLog], None]] = []
        self._event_callbacks: list[Callable[[LogEventType, dict[str, Any]], None]] = []

    # ----------------------------------------------------------------------
    # Callback Subscription Interface (For Member C - Web UI / Streamlit)
    # ----------------------------------------------------------------------
    def log_arbitration(self, *, finding_id, target_id, decision, reason, role):
        record = {'type': 'arbitration', 'timestamp': datetime.now(UTC).isoformat(),
                  'agent_role': 'arbiter', 'finding_id': finding_id, 'target_id': target_id,
                  'decision': decision, 'reason': reason, 'source_role': role}
        record = self._clean_data(record)
        self._append_jsonl(record)
        self._emit_event(LogEventType.ARBITRATION, record)

    def register_step_callback(self, callback: Callable[[StepLog], None]) -> None:
        """Register callback invoked whenever a full StepLog is generated."""
        self._step_callbacks.append(callback)

    def register_event_callback(self, callback: Callable[[LogEventType, dict[str, Any]], None]) -> None:
        """Register fine-grained event callback for UI animation or progress bars."""
        self._event_callbacks.append(callback)

    def _emit_event(self, event_type: LogEventType, payload: dict[str, Any]) -> None:
        """Notify all event listeners."""
        for cb in self._event_callbacks:
            try:
                cb(event_type, payload)
            except Exception as e:  # noqa: BLE001
                self.console.print(f"[dim red]Event callback error: {e}[/dim red]")

    # ----------------------------------------------------------------------
    # Core Logging Methods
    # ----------------------------------------------------------------------
    def log_node(self, node, phase, *, duration_ms=0, file_path=None, unit_id=None, details=None):
        record = {'type': 'node', 'session_id': self.session_id, 'node': node, 'phase': phase,
                  'duration_ms': duration_ms, 'file_path': file_path, 'unit_id': unit_id,
                  'timestamp': datetime.now(UTC).isoformat()}
        if details is not None:
            record['details'] = self._clean_data(details)
        record = self._clean_data(record)
        self._append_jsonl(record)
        self._emit_event(LogEventType.NODE, record)

    def log_skill(self, name, source_sha256):
        record = {'type': 'node', 'node': 'skill:' + name, 'phase': 'loaded',
                  'session_id': self.session_id, 'source_sha256': source_sha256,
                  'timestamp': datetime.now(UTC).isoformat()}
        self._append_jsonl(record)
        self._emit_event(LogEventType.NODE, record)

    def log_session_start(self, task_id: str, task_description: str, code_context_preview: str = "") -> None:
        """Log the initialization of a review session."""
        safe_description = self._clean(task_description)
        safe_preview = self._clean(code_context_preview) if code_context_preview else ""
        if self.console_enabled:
            table = Table(title="🚀 Code Review Agent Session Started", border_style="blue")
            table.add_column("Field", style="bold cyan")
            table.add_column("Value", style="white")
            table.add_row("Session ID", self.session_id)
            table.add_row("Task ID", task_id)
            table.add_row("Description", safe_description)
            if safe_preview:
                preview = safe_preview[:200] + ("..." if len(safe_preview) > 200 else "")
                table.add_row("Context Preview", preview)
            self.console.print(table)

        record = self._clean_data({
            "type": LogEventType.SESSION_START.value,
            "session_id": self.session_id,
            "task_id": task_id,
            "task_description": safe_description,
            "timestamp": datetime.now(UTC).isoformat(),
        })
        self._append_jsonl(record)
        self._emit_event(LogEventType.SESSION_START, record)

    def log_step(self, step: StepLog, token_usage: TokenUsage | None = None) -> None:
        """Log a complete ReAct step (Thought -> Action -> Observation)."""
        # Redact secrets if enabled
        safe_thought = self._clean(step.thought)
        safe_obs = self._clean(step.observation) if step.observation else None
        safe_action_input = self._clean_data(step.action_input) if step.action_input else None

        # 1. Console render
        if self.console_enabled:
            self._render_step_to_console(step.step_number, safe_thought, step.action, safe_action_input, safe_obs, step.duration_ms)

        # 2. Append to JSONL
        record = {
            "type": LogEventType.STEP.value,
            "session_id": self.session_id,
            "step_number": step.step_number,
            "agent_role": step.agent_role,
            "thought": safe_thought,
            "action": step.action,
            "action_input": safe_action_input,
            "observation": safe_obs,
            "duration_ms": step.duration_ms,
            "token_usage": token_usage.model_dump() if token_usage else None,
            "timestamp": step.timestamp,
        }
        self._append_jsonl(record)

        # 3. Notify subscribers
        for cb in self._step_callbacks:
            try:
                cb(step)
            except Exception as e:  # noqa: BLE001
                self.console.print(f"[dim red]Step callback error: {e}[/dim red]")

        self._emit_event(LogEventType.STEP, record)

    def log_final_review(self, final_answer: str, review_result: ReviewResult | None = None) -> None:
        """Log final review conclusion with markdown formatting and structured findings."""
        safe_answer = self._clean(final_answer)

        if self.console_enabled:
            panel = Panel(
                Text(safe_answer, style="white"),
                title="🟣 [bold magenta]FINAL CODE REVIEW REPORT[/bold magenta]",
                border_style="magenta",
                padding=(1, 2),
            )
            self.console.print(panel)

            if review_result and review_result.issues:
                issue_table = Table(title="🔍 Detected Code Issues", border_style="yellow")
                issue_table.add_column("Severity", style="bold")
                issue_table.add_column("Category", style="cyan")
                issue_table.add_column("Location", style="dim")
                issue_table.add_column("Description", style="white")

                for issue in review_result.issues:
                    color = "red" if issue.severity == "critical" else ("yellow" if issue.severity == "major" else "blue")
                    loc = f"{issue.file_path or 'file'}:{issue.line_number or '?'}"
                    issue_table.add_row(f"[{color}]{issue.severity.upper()}[/{color}]", issue.category, loc, self._clean(issue.description))
                self.console.print(issue_table)

        record = self._clean_data({
            "type": LogEventType.FINAL_ANSWER.value,
            "session_id": self.session_id,
            "final_answer": safe_answer,
            "summary": self._clean(review_result.summary) if review_result else "Review completed.",
            "total_steps": review_result.total_steps if review_result else None,
            "total_duration_seconds": review_result.total_duration_seconds if review_result else None,
            "issues": [i.model_dump() for i in review_result.issues] if (review_result and review_result.issues) else [],
            "timestamp": datetime.now(UTC).isoformat(),
        })
        self._append_jsonl(record)
        self._emit_event(LogEventType.FINAL_ANSWER, record)

    def log_guardrail_stop(self, reason: str, max_iterations: int, current_iteration: int) -> None:
        """Log when an iteration guardrail or safety circuit breaker triggers."""
        safe_reason = self._clean(reason)
        if self.console_enabled:
            panel = Panel(
                f"[bold red]Stopped by Safe Guardrail:[/bold red] {safe_reason}\n"
                f"[dim]Iterations executed: {current_iteration} / Max: {max_iterations}[/dim]",
                title="⚠️ [bold red]SAFETY GUARDRAIL TRIGGERED[/bold red]",
                border_style="red",
                padding=(1, 2),
            )
            self.console.print(panel)

        record = self._clean_data({
            "type": LogEventType.GUARDRAIL_STOP.value,
            "session_id": self.session_id,
            "reason": safe_reason,
            "current_iteration": current_iteration,
            "max_iterations": max_iterations,
            "timestamp": datetime.now(UTC).isoformat(),
        })
        self._append_jsonl(record)
        self._emit_event(LogEventType.GUARDRAIL_STOP, record)

    # ----------------------------------------------------------------------
    # Helper Renderers
    # ----------------------------------------------------------------------
    def _render_step_to_console(
        self,
        step_num: int,
        thought: str,
        action: str | None,
        action_input: dict[str, Any] | None,
        observation: str | None,
        duration_ms: float,
    ) -> None:
        self.console.rule(f"[bold cyan]Turn {step_num}[/bold cyan] ({duration_ms:.1f}ms)")

        # 🔵 Thought
        if thought:
            self.console.print(
                Panel(thought.strip(), title="🔵 [cyan]THOUGHT (Reasoning)[/cyan]", border_style="cyan", padding=(0, 1))
            )

        # 🟡 Action
        if action:
            args_str = json.dumps(action_input or {}, indent=2, ensure_ascii=False)
            self.console.print(
                Panel(
                    f"[bold yellow]Tool:[/bold yellow] {action}\n[dim]Arguments:\n{args_str}[/dim]",
                    title="🟡 [yellow]ACTION (Tool Execution)[/yellow]",
                    border_style="yellow",
                    padding=(0, 1),
                )
            )

        # 🟢 Observation
        if observation is not None:
            preview = observation.strip()
            if len(preview) > 1200:
                preview = preview[:1200] + f"\n... [dim](+ {len(observation) - 1200} characters truncated for display)[/dim]"
            self.console.print(
                Panel(preview, title="🟢 [green]OBSERVATION (Tool Result)[/green]", border_style="green", padding=(0, 1))
            )

    def _append_jsonl(self, data: dict[str, Any]) -> None:
        safe_data = self._clean_data(data)
        with open(self.jsonl_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(safe_data, ensure_ascii=False) + "\n")

    def _clean(self, text: str) -> str:
        if not self.redact_secrets or not text:
            return text
        return self.SECRET_PATTERN.sub("[REDACTED_SECRET]", text)

    def _clean_data(self, data: Any) -> Any:
        if isinstance(data, dict):
            return {k: self._clean_data(v) for k, v in data.items()}
        elif isinstance(data, list):
            return [self._clean_data(item) for item in data]
        elif isinstance(data, str):
            return self._clean(data)
        return data

    # ----------------------------------------------------------------------
    # Evaluation & Replay Utilities (For Member D - Benchmark Evaluation)
    # ----------------------------------------------------------------------
    @classmethod
    def load_trace(cls, jsonl_file_path: str) -> list[dict[str, Any]]:
        """Load and return all recorded event dictionaries from a .jsonl file."""
        records = []
        path = Path(jsonl_file_path)
        if not path.exists():
            return records
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
        return records

    @classmethod
    def summarize_session_metrics(cls, jsonl_file_path: str) -> dict[str, Any]:
        """Calculate metrics (tool call count, pass/fail, duration) from trace."""
        records = cls.load_trace(jsonl_file_path)
        steps = [r for r in records if r.get("type") == "step"]
        tools_called = [r.get("action") for r in steps if r.get("action")]
        guardrail_hit = any(r.get("type") == "guardrail_stop" for r in records)
        final_answer = next((r.get("final_answer") for r in records if r.get("type") == "final_answer"), None)

        return {
            "total_steps": len(steps),
            "tools_called": tools_called,
            "unique_tools": list(set(tools_called)),
            "guardrail_triggered": guardrail_hit,
            "has_final_answer": bool(final_answer),
        }
