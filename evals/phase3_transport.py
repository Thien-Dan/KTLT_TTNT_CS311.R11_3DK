"""Instrument the actual LLM boundary; offline responses are explicitly fixtures."""

import json
import re
import time

from agent.compressor import estimate_tokens
from agent.loop import call_provider
from agent.parser import ReActParser
from agent.state import TokenUsage
from evals.phase3_cases import DATA
from rag.catalog import RuleCatalog


class ObservedTransport:
    def __init__(self, config, mode, *, role="single", chat=False):
        self.config, self.mode, self.role, self.chat = config, mode, role, chat
        self.calls = []
        self.raw_issues = []
        self.current_file = ""
        self.offline = json.loads((DATA / "offline_review.json").read_text(encoding="utf-8"))
        self.tokens = TokenUsage()
        self.known_rules = {}
        self.catalog = RuleCatalog().by_id if mode == "offline" else {}

    def scripted(self, messages):
        if self.chat:
            # Deliberately modest transport fixture, not a canned "correct"
            # answer for each question. Mechanical checks can (and do) fail.
            return json.dumps({"final_answer": {
                "answer": "Đây là phản hồi giả lập để kiểm tra đường truyền hội thoại, không phải đánh giá mã nguồn.",
                "citation_ids": ["review:summary"], "suggestions": [], "suggested_edits": []}}, ensure_ascii=False)
        context = messages[-1]["content"]
        rules = self.known_rules.setdefault(self.current_file, {})
        def collect(item):
            if isinstance(item, dict):
                rid = item.get("rule_id")
                if rid:
                    if all(k in item for k in ("url", "standard", "title", "excerpt")):
                        rules[rid] = item
                    elif rid in self.catalog:
                        rules[rid] = self.catalog[rid]
                for value in item.values():
                    collect(value)
            elif isinstance(item, list):
                for value in item:
                    collect(value)
            elif isinstance(item, str) and item.startswith(("{", "[")):
                try:
                    collect(json.loads(item))
                except ValueError:
                    pass
        for line in context.splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            collect(item)
        decoder = json.JSONDecoder()
        for match in re.finditer(r"[\[{]", context):
            try:
                item, _ = decoder.raw_decode(context[match.start():])
            except ValueError:
                continue
            collect(item)
        rows = [r for r in self.offline.get(self.current_file, [])
                if self.role in ("single", r["role"])]
        missing = [r["rule"] for r in rows if r["rule"] not in rules]
        if missing:
            return json.dumps({"action": "knowledge_retriever", "action_input": {
                "query": " ".join(self.catalog[key]["title"] + " " + self.catalog[key]["excerpt"] for key in missing),
                "top_k": 8}})
        issues = [{'category': 'other', 'confidence': 0.8, "file_path": self.current_file, "line_number": r["line"],
                   "severity": r["severity"], "description": r["description"],
                   "suggested_fix": r["fix"], "citations": [
                       {key: rules[r["rule"]][key] for key in ("rule_id", "standard", "title", "excerpt", "url")}]}
                  for r in rows]
        return json.dumps({"final_answer": {"complete": True, "issues": issues}}, ensure_ascii=False)

    def __call__(self, messages):
        started = time.perf_counter()
        usage = TokenUsage()
        error = None
        final_json_valid = None
        declared_complete = None
        try:
            if self.mode == "live":
                response, usage = call_provider(self.config, messages)
            else:
                response = self.scripted(messages)
                usage = TokenUsage(prompt_tokens=estimate_tokens(json.dumps(messages, ensure_ascii=False)),
                                   completion_tokens=estimate_tokens(response))
            action = ReActParser.parse(response)
            if action.is_final:
                    value = action.final_answer
                    try:
                        obj = json.loads(value)
                    except (ValueError, TypeError):
                        blocks = re.findall(r"```(?:json)?\s*(.*?)```", value or "", re.DOTALL)
                        try:
                            obj = json.loads(blocks[0]) if blocks else {}
                        except ValueError:
                            obj = {}
                    final_json_valid = isinstance(obj, dict) and bool(obj)
                    if isinstance(obj, dict):
                        if "complete" in obj:
                            declared_complete = obj.get("complete")
                        elif "coverage_status" in obj:
                            declared_complete = obj.get("coverage_status") == "full"
                    if not self.chat and isinstance(obj, dict) and isinstance(obj.get("issues"), list):
                        self.raw_issues.extend(obj["issues"])
            return response, usage
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            self.tokens.add(usage.prompt_tokens, usage.completion_tokens)
            self.calls.append({"file": self.current_file, "role": self.role,
                               "elapsed_ms": (time.perf_counter() - started) * 1000,
                               "prompt_tokens": usage.prompt_tokens,
                               "completion_tokens": usage.completion_tokens,
                               "final_json_valid": final_json_valid,
                               "declared_complete": declared_complete,
                               "usage_known": bool(usage.total_tokens), "error": error})
