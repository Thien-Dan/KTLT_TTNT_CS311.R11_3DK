"""Multi-Agent Orchestration module for parallel specialist reviews and arbiter deduplication."""

import hashlib
import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from typing import Any

from agent.checkpointer import get_sqlite_checkpointer
from agent.config import AgentConfig
from agent.finding_evidence import anchor_registry, rule_family
from agent.impact_plan import plan_impact
from agent.logger import AgentLogger
from agent.redaction import redact
from agent.review_output import AnalysisFailure
from agent.review_policy import requires_security_followup, unit_iteration_allowance
from agent.review_units import unit_id
from agent.review_work import REVIEWER_FOR_CATEGORY, verification_work
from agent.runtime_budget import RuntimeBudget
from agent.specialist_cache import SpecialistCache
from agent.specialists import (
    PerfSpecialist,
    SecuritySpecialist,
    StyleSpecialist,
    TestSpecialist,
)
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import (
    DEFAULT_TASK_DESCRIPTION,
    AnalysisResult,
    ReActAnalyzer,
    ReviewWorkflow,
)
from rag.citations import validate_issue_citations
from tools.rag_tools import KnowledgeRetrieverTool

SPECIALIST_CLASSES = {
    "security": SecuritySpecialist,
    "perf": PerfSpecialist,
    "style": StyleSpecialist,
    "test": TestSpecialist,
}


def _adaptive_role_plan(path: str, diff: str, *, has_pinned_tree: bool, retriever: Any,
                        roles: tuple[str, ...], pending_roles: set[str]) -> tuple[tuple[str, ...], dict[str, str]]:
    """Deterministically prune specialists that cannot add signal on this unit (0 LLM tokens)."""
    import re as _re
    from rag.catalog import rule_applies

    low_path = path.replace("\\", "/").lower()
    is_doc = low_path.endswith((".rst", ".md", ".txt", ".adoc"))
    is_test = ("/tests/" in f"/{low_path}" or low_path.startswith("tests/")
               or low_path.rsplit("/", 1)[-1].startswith("test_")
               or low_path.endswith("_test.py"))
    added_lines = "\n".join(line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))

    skipped: dict[str, str] = {}
    active: list[str] = []
    for role in roles:
        if role in pending_roles:
            active.append(role)
            continue
        if is_doc:
            skipped[role] = "Tệp tài liệu; chỉ dùng làm ngữ cảnh anh em cho tệp mã nguồn."
            continue
        if role == "test" and not has_pinned_tree and not is_test:
            skipped[role] = "Chế độ diff rời không có cây test repository."
            continue
        if role == "style":
            has_conv = any(
                r.get("content_kind") == "project_rule" and rule_applies(r, path)
                for r in getattr(retriever, "rules", [])
            )
            has_style_signal = bool(
                low_path.endswith((".ts", ".tsx"))
                or _re.search(r"except\s*:|=\s*\[\s*\]|=\s*\{\s*\}", added_lines)
            )
            if not has_conv and not has_style_signal:
                skipped[role] = "Không có quy ước CONV-* khớp tệp hoặc dấu hiệu vi phạm style."
                continue
        if role == "security":
            has_sec_signal = (
                requires_security_followup(path, diff)
                or bool(_re.search(
                    r"\b(sql|select\b|insert\b|update\b|delete\b|execute|cursor|token|secret|password|passwd|api_key|"
                    r"auth|jwt|cookie|session|eval|exec|subprocess|popen|shell|pickle|yaml\.load|http|https|url|"
                    r"request|chmod|system|hashlib|md5|sha1|hmac|ssl|verify|open\(|path|tarfile|zipfile)\b",
                    added_lines,
                    _re.IGNORECASE,
                ))
            )
            if is_test and not has_sec_signal:
                skipped[role] = "Tệp test không có tín hiệu bảo mật trong các dòng thay đổi."
                continue
            if not has_sec_signal:
                skipped[role] = "Không phát hiện bề mặt tấn công hay tín hiệu bảo mật trong các dòng thay đổi."
                continue
        active.append(role)
    return tuple(active), skipped


class MultiAgentOrchestrator:
    """Coordinates specialist agents running with independent checkpoints, followed by Arbiter deduplication."""

    def __init__(
        self,
        config: AgentConfig | None = None,
        db_path: str = "logs/checkpoints.db",
        repo_root: str = ".",
        max_workers: int = 4,
        llm_engines: dict[str, Callable[[list[dict[str, str]]], tuple[str, TokenUsage]]] | None = None,
        github_client=None,
    ) -> None:
        self.config = config or AgentConfig()
        self.db_path = db_path
        self.repo_root = repo_root
        self.max_workers = max_workers
        self.review_roles = tuple(SPECIALIST_CLASSES)
        self._injected_engines = llm_engines is not None
        self.llm_engines = llm_engines or {}
        self.retriever = KnowledgeRetrieverTool()
        self.github_client = github_client
        self.cache = SpecialistCache(self.db_path)

    def _engine(self, role):
        if not self._injected_engines:
            return None
        engine = self.llm_engines.get(role)
        if not callable(engine):
            raise AnalysisFailure('specialist_engine_missing', 'Engine được inject phải có callable cho role: ' + role)
        return engine

    def should_stage_review(self, unit_count):
        """Use a single first-pass call per unit when dedicated reviews would contend for turns."""
        return unit_count >= 12 or (unit_count >= 5 and (
            unit_count * len(SPECIALIST_CLASSES) * 2 > self.config.max_review_model_calls
            or unit_count * len(SPECIALIST_CLASSES) * 6000 > self.config.max_review_tokens
        ))

    def plan_review(self, state):
        if self._injected_engines and not callable(self.llm_engines.get('planner')):
            raise AnalysisFailure('impact_plan_unavailable', 'Mock cần planner engine riêng; không tự chuyển sang provider thật.')
        engine = self._engine('planner')
        if engine is None and not self.config.api_key:
            raise AnalysisFailure('impact_plan_unavailable', 'Chưa cấu hình model cho planner.')
        focus = state.get('task_description', '')
        context = dict(state, task_description='' if focus == DEFAULT_TASK_DESCRIPTION else focus)
        return plan_impact(context, self.config, self.cache,
                           {role: getattr(cls, 'rag_categories', []) for role, cls in SPECIALIST_CLASSES.items()},
                           self.retriever.current().catalog.fingerprint, engine)

    def _shared_source(self, state):
        from agent.conversation import SnapshotIndex
        from agent.source_context import SnapshotSource

        sources = state.get('_snapshot_sources', {})
        thread = state['thread_id']
        if thread not in sources:
            snapshot = '\n'.join(state.get('snapshot_diffs', {}).values()) or state['diff']
            target = state.get('github_pr') or state.get('review_source', {}).get('github_context')
            if len(sources) >= 2:
                sources.pop(next(iter(sources)))
            sources[thread] = SnapshotSource(
                SnapshotIndex(snapshot), hashlib.sha256(snapshot.encode()).hexdigest(),
                target=target, client=self.github_client, progress_cache=self.cache, thread_id=thread,
            )
        return sources[thread]

    def _scan_unit(self, state, key, budget, source, retriever):
        cached = self.cache.get(key, 'scan')
        if cached is None:
            engine = self._engine('scan' if 'scan' in self.llm_engines else 'security')
            analyzer = ReActAnalyzer(config=self.config, repo_root=self.repo_root, retriever=retriever,
                                     github_client=self.github_client, llm_engine=engine)
            started = time.monotonic()
            try:
                result = analyzer(dict(state, thread_id=state['thread_id'] + '_scan', _budget=budget,
                                       _review_capabilities={role: getattr(cls, 'rag_categories', []) for role, cls in SPECIALIST_CLASSES.items()},
                                       _shared_source=source, _unit_max_iterations=2))
            except Exception as exc:
                self.cache.attempt(key, 'scan', getattr(exc, 'token_usage', TokenUsage()),
                                   getattr(exc, 'model_calls', 0), (time.monotonic() - started) * 1000)
                if isinstance(exc, AnalysisFailure):
                    prompt, completion, exc.model_calls = self.cache.costs(key)
                    exc.token_usage = TokenUsage(prompt_tokens=prompt, completion_tokens=completion)
                    exc.processing_ms = self.cache.duration(key)
                    if exc.code in {'invalid_review_output', 'invalid_review_json', 'invalid_review_schema',
                                    'invalid_review_work', 'invalid_review_mode', 'analysis_guardrail'}:
                        failure = AnalysisFailure('scan_protocol_failed', 'Scan chưa trả output hợp lệ sau một lượt sửa; không giao specialist để sửa định dạng.',
                                                  token_usage=exc.token_usage)
                        failure.model_calls, failure.processing_ms = self.cache.costs(key)[2], self.cache.duration(key)
                        raise failure from exc
                raise
            self.cache.attempt(key, 'scan', result.token_usage, result.model_calls, (time.monotonic() - started) * 1000)
            self.cache.save(key, 'scan', result.model_dump())
        else:
            result = AnalysisResult.model_validate(cached)

        evidence = [*state.get('knowledge', []), *result.knowledge]
        valid = validate_issue_citations(result.issues, evidence,
            code_diffs={state['files'][0]['file_path']: state['diff']})

        def work_failure(message):
            prompt, completion, calls = self.cache.costs(key)
            error = AnalysisFailure('invalid_review_work', message,
                                    token_usage=TokenUsage(prompt_tokens=prompt, completion_tokens=completion))
            error.model_calls, error.processing_ms = calls, self.cache.duration(key)
            return error

        checked = set(result.checked_scope)
        if checked - SPECIALIST_CLASSES.keys():
            raise work_failure('Phạm vi scan không nằm trong registry reviewer.')
        questions = [*state.get('_planned_questions', []), *[item.model_dump() for item in result.followups]]
        for issue in valid:
            reviewer = next((role for role, cls in SPECIALIST_CLASSES.items()
                             if issue.category in getattr(cls, 'rag_categories', [])),
                            REVIEWER_FOR_CATEGORY.get(issue.category))
            if not reviewer:
                raise work_failure('Ứng viên chưa có reviewer phụ trách; không thể coi đã kiểm chứng.')
            questions.append({'reviewer': reviewer,
                              'question': f'Kiểm chứng ứng viên tại {issue.file_path}:{issue.line_number}: {issue.description}'[:2000]})
        try:
            work = verification_work(questions, unit_id(state['diff']), SPECIALIST_CLASSES)
        except ValueError as exc:
            raise work_failure('Công việc scan phải dùng reviewer đã đăng ký.') from exc
        scan_complete = (
            result.coverage_status == 'full' and checked.issuperset(SPECIALIST_CLASSES)
            and not result.missing_context and not result.unsupported_count and not valid and not work
            and not requires_security_followup(state['files'][0]['file_path'], state['diff'])
        )
        prompt, completion, calls = self.cache.costs(key)
        reasons = list(result.missing_context)
        if not scan_complete:
            reasons.append('Lượt kiểm tra ban đầu đã chạy. Phần này cần phân tích chuyên sâu.')
        coverage = {'scan': {'execution_status': 'completed', 'coverage_status': 'full' if scan_complete else 'partial',
                             'checked_scope': sorted(checked), 'missing_context': reasons,
                             'work': work, 'candidates': [item.model_dump() for item in valid],
                             'has_unresolved_evidence': not result.complete or bool(result.unsupported_count)}}
        return AnalysisResult(
            summary=result.summary, issues=[], knowledge=evidence, complete=scan_complete,
            unsupported_count=result.unsupported_count + len(result.issues) - len(valid),
            missing_context=reasons, role_coverage=coverage, model_calls=calls,
            token_usage=TokenUsage(prompt_tokens=prompt, completion_tokens=completion),
            processing_ms=self.cache.duration(key),
        )

    def analyze(self, state: dict) -> AnalysisResult:
        """Analyze one file in parallel inside a durable parent HITL workflow.

        A file commits only after all roles return. Completed parent files are
        never repeated on processing resume; a failed atomic file may be retried.
        """
        retriever = self.retriever.current()
        expected = state.get('catalog_fingerprint')
        if expected and expected not in {'custom', retriever.catalog.fingerprint}:
            raise AnalysisFailure('catalog_changed', 'Kho tri thức đã đổi; cần bắt đầu phiên review mới.')
        key = self.cache.key(state, self.config, retriever.catalog.fingerprint)
        self.cache.register(key, state['thread_id'])
        self.cache.ensure_cost_floor(key, state.get('_previous_unit_cost', {}))
        def costs():
            return self.cache.costs(key)
        def duration():
            return self.cache.duration(key)
        prompt, completion, calls = costs()
        used_calls = state.get('model_call_count', 0) + calls
        budget = RuntimeBudget(self.config, used_calls=used_calls,
            used_tokens=state.get('token_usage', {}).get('total_tokens', 0) + prompt + completion,
            cancelled=state.get('_should_pause'), pause_on_cancel=True,
            used_seconds=(state.get('analysis_runtime_ms', 0) + duration()) / 1000)
        source = self._shared_source(state)
        previous = state.get('_previous_unit_cost', {})
        protocol_retry = previous.get('roles', {}).get('scan', {}).get('error_code') == 'scan_protocol_failed'
        if state.get('review_pass') == 'scan':
            return self._scan_unit(state, key, budget, source, retriever)
        if protocol_retry:
            repaired = self._scan_unit(state, key, budget, source, retriever)
            if repaired.complete and not state.get('_handoffs'):
                return repaired
            previous = dict(previous, roles=repaired.role_coverage)
            result = self.analyze(dict(state, review_pass='deep', _previous_unit_cost=previous))
            return result.model_copy(update={'role_coverage': repaired.role_coverage | result.role_coverage})

        iterations = unit_iteration_allowance(state, self.config, used_calls, role_count=len(SPECIALIST_CLASSES))
        review_notes = ''
        roles = tuple(SPECIALIST_CLASSES)
        work = {item['task_id']: dict(item) for coverage in previous.get('roles', {}).values()
                for item in coverage.get('work', [])}
        uid = unit_id(state['diff'])
        verification_work(state.get('_planned_questions', []), uid, SPECIALIST_CLASSES, work=work)
        shared_evidence = {identity: page for coverage in previous.get('roles', {}).values()
                           for identity, page in coverage.get('evidence', {}).items()}
        logger = AgentLogger(log_dir=self.config.log_dir, session_id=f"graph_{state['thread_id']}", console_enabled=False)
        for transfer in state.get('_handoffs', []):
            decision = transfer['decision']
            shared_evidence.update(transfer['pages'])
            question = {'reviewer': transfer['reviewer'], 'evidence_ids': list(transfer['pages']),
                        'question': (f"Recheck {decision['target_anchor']} from {transfer['origin']} "
                                     f"({decision['outcome']} {decision['finding_id']}): {decision['reason']}")[:2000]}
            linked = verification_work([question], uid, SPECIALIST_CLASSES)[0]
            linked['handoff'] = transfer['task']
            linked['disputed'] = decision['finding_id']
            work.setdefault(linked['task_id'], linked)
        if state.get('review_pass') == 'deep':
            scan = previous.get('roles', {}).get('scan', {})
            checked = set(scan.get('checked_scope', []))
            path = state['files'][0]['file_path']
            pending = set(roles) - checked
            pending.update(item['reviewer'] for item in work.values() if item['status'] == 'pending')
            pending.update(role for role, info in previous.get('roles', {}).items()
                           if role in SPECIALIST_CLASSES and info.get('coverage_status') == 'partial')
            if requires_security_followup(path, state['diff']):
                pending.add('security')
            if pending:
                roles = tuple(role for role in roles if role in pending)
            notes = scan.get('missing_context', previous.get('missing_context', []))[:2]
            candidates = [
                f"L{i['line_number']}: {i['description'][:240]}"
                for i in scan.get('candidates', [])
            ]
            review_notes = '\n'.join([*candidates[:3], *notes])[:1400]

        skipped_roles: dict[str, str] = {}
        if self.config.adaptive_routing and state.get('review_pass') != 'deep':
            pending_roles = {item['reviewer'] for item in work.values() if item['status'] == 'pending'}
            roles, skipped_roles = _adaptive_role_plan(
                state['files'][0]['file_path'],
                state['diff'],
                has_pinned_tree=bool(source.target.get('head_sha')),
                retriever=retriever,
                roles=roles,
                pending_roles=pending_roles,
            )

        slots = {}
        registry = self.cache.get(key, 'finding_registry') or {}
        for item in self.cache.get(key, 'verification_queue') or []:
            work.setdefault(item['task_id'], item)
        for item in work.values():
            stored = (registry.get(item['task_id']) or {}).get('work', {})
            if set(item['evidence_ids']) <= set(stored.get('evidence_ids', [])):
                item.update(stored)
            else:
                item['evidence_ids'] = sorted(set(item['evidence_ids']) | set(stored.get('evidence_ids', [])))
                item['status'] = 'pending'
        for entry in registry.values():
            shared_evidence.update(entry['result'].get('source_evidence', {}))
        known = {}
        prior_units = {unit_id(diff): diff for diff in state.get('file_diffs', [])} if work else {}
        prior_lines = {}
        for issue in state.get('issues', []):
            if not issue.get('finding_id') or issue.get('review_status') == 'dismissed' or not issue.get('origin_unit_id'):
                continue
            anchor = ('+' if issue.get('side') == 'NEW' else '-') + str(issue['line_number'])
            if state.get('anchor_owners', {}).get(issue['file_path'], {}).get(anchor) == issue['origin_unit_id']:
                known[issue['finding_id']] = {'file_path': issue['file_path'], 'anchor': anchor,
                    'category': issue['category'], 'origin_unit_id': issue['origin_unit_id'], 'description': issue['description'][:280]}
                owner = issue['origin_unit_id']
                if owner in prior_units and owner != uid:
                    if owner not in prior_lines:
                        prior_lines[owner] = anchor_registry(prior_units[owner])
                    if anchor in prior_lines[owner]:
                        side, number, text = prior_lines[owner][anchor]
                        if len(text) <= 500 and redact(text) == text:
                            eid = f'diff:{owner}:{anchor}'
                            known[issue['finding_id']]['evidence_id'] = eid
                            shared_evidence[eid] = {'citation_id': eid, 'kind': 'diff', 'file_path': issue['file_path'],
                                'lines': [{'new_line' if side == 'NEW' else 'old_line': number, 'text': text}]}

        def review(role, assigned_item, slot):
            assigned = [assigned_item] if assigned_item else []
            references = {k: v for k, v in known.items() if REVIEWER_FOR_CATEGORY.get(v['category']) == role}
            references = dict(list(references.items())[-6:])
            dispute = assigned[0].get('disputed') if assigned else None
            if dispute in known:
                references[dispute] = known[dispute]
            cached = self.cache.get(key, slot)
            if cached and all(not d.get('finding_id') or d['finding_id'] in references for d in cached.get('work_decisions', [])):
                return AnalysisResult.model_validate(cached)
            specialist = SPECIALIST_CLASSES[role](
                config=self.config, repo_root=self.repo_root, retriever=retriever,
                llm_engine=(lambda messages: self._engine(role)(messages)) if self._injected_engines else None,
                memory_db_path=self.db_path,
                github_client=self.github_client)
            started = time.monotonic()
            try:
                needed = {identity for item in assigned for identity in item.get('evidence_ids', [])}
                if assigned:
                    needed.update(ref['evidence_id'] for ref in references.values() if 'evidence_id' in ref)
                for item in assigned:
                    needed.update(item.get('decision', {}).get('evidence_ids', []))
                    for answer in item.get('answers', {}).values():
                        needed.update(answer['evidence_ids'])
                supplied = {eid: shared_evidence[eid] for eid in sorted(needed) if eid in shared_evidence}
                if assigned:
                    logger.log_node('verification_input', 'start', unit_id=uid, details={
                        'role': role, 'task': assigned[0]['task_id'], 'references': list(references),
                        'evidence': list(supplied), 'open_queries': len(assigned[0].get('searches', []))})
                result = specialist(dict(state, thread_id=f"{state['thread_id']}_{role}", _budget=budget,
                                         _shared_source=source, _unit_max_iterations=iterations,
                                         _review_evidence=supplied, review_roles=list(SPECIALIST_CLASSES),
                                         _known_findings=references, _refinement_context=review_notes, _review_work=assigned))
                if any(item.reviewer not in SPECIALIST_CLASSES for item in result.followups):
                    error = AnalysisFailure('invalid_review_work', 'Reviewer followup không nằm trong registry.', token_usage=result.token_usage)
                    error.model_calls = result.model_calls
                    raise error
            except Exception as exc:
                self.cache.attempt(key, role, getattr(exc, 'token_usage', TokenUsage()), getattr(exc, 'model_calls', 0), (time.monotonic()-started)*1000)
                raise
            self.cache.attempt(key, role, result.token_usage, result.model_calls, (time.monotonic()-started)*1000)
            resolved = {item.task_id for item in result.work_decisions if item.outcome != 'unresolved'}
            own_complete = (result.followups and role in result.checked_scope
                            and not result.missing_context and not result.unsupported_count
                            and all(item['task_id'] in resolved for item in assigned))
            if (result.complete or own_complete) and not dispute:
                self.cache.save(key, slot, result.model_dump())
            return result

        results, failures, dispatched = {}, {}, set()
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            for _ in range(max(1, self.config.max_iterations)):
                jobs = {}
                scheduled = {}
                pending_count = sum(item['status'] == 'pending' for item in work.values())
                if state.get('review_pass') == 'deep' and roles:
                    future_units = sum(u['coverage_status'] == 'partial' and u['unit_id'] != uid
                                       for f in state.get('file_coverage', {}).values() for u in f['units'])
                    iterations = budget.turns(max(len(roles), pending_count), future_units)
                logger.log_node('verification_round', 'start', unit_id=uid, details={
                    'roles': list(roles), 'pending': pending_count, 'iterations': iterations,
                    'spent_calls': budget.calls, 'spent_tokens': budget.tokens, 'reconciling': bool(state.get('reconciling'))})
                for role in roles:
                    if role in failures:
                        continue
                    queue = sorted((item for item in work.values() if item['reviewer'] == role and item['status'] == 'pending'),
                                   key=lambda item: (bool(item.get('decision')), not item.get('handoff'),
                                                     not item['evidence_ids']))
                    for current in queue or [{}]:
                        answers = {}
                        for child_id in current.get('children', []):
                            child = work.get(child_id, {})
                            if child.get('status') in ('confirmed', 'rejected', 'already_reported'):
                                answer = child['decision']
                                answers[child_id] = {'question': child['question'][:350], 'outcome': child['status'],
                                                     'reason': answer['reason'][:600], 'evidence_ids': answer['evidence_ids']}
                        cursors = tuple(sorted((s['query'], s['prefix'], s['next_offset'])
                                               for s in current.get('searches', []) if s['next_offset'] is not None))
                        identity = (role, current.get('task_id'), tuple(current.get('evidence_ids', [])), cursors, tuple(answers))
                        if identity in dispatched:
                            continue
                        assigned_item = dict(current, answers=answers) if answers else current
                        scheduled[role] = assigned_item
                        assigned_list = [assigned_item] if assigned_item else []
                        slot = role + ':' + hashlib.sha256(json.dumps(assigned_list, sort_keys=True).encode()).hexdigest()[:16]
                        prior = previous.get('roles', {}).get(role, {})
                        if not assigned_list and prior.get('coverage_status') == 'full':
                            slot = prior.get('cache_slot', slot)
                        slots[role] = slot
                        jobs[role] = executor.submit(review, role, assigned_item, slot)
                        dispatched.add(identity)
                        break
                if not jobs:
                    break
                # Do not mutate shared work while parallel reviewers are reading it.
                completed = {}
                for role, future in jobs.items():
                    try:
                        completed[role] = future.result()
                    except Exception as exc:  # noqa: BLE001 -- retain every failure for safe partial results
                        failures[role] = exc
                        logger.log_node('verification_failure', 'error', unit_id=uid, details={
                            'role': role, 'task': scheduled[role].get('task_id'),
                            'error': getattr(exc, 'code', type(exc).__name__), 'calls': getattr(exc, 'model_calls', 0)})
                for role, result in completed.items():
                    results[role] = result
                    shared_evidence.update(result.source_evidence)
                    for decision in result.work_decisions:
                        item = work.get(decision.task_id)
                        if item is None or item['reviewer'] != role:
                            raise AnalysisFailure('invalid_review_work', 'Quyết định phải thuộc công việc của reviewer hiện tại.')
                        item.update(status='pending' if decision.outcome == 'unresolved' or result.unsupported_count else decision.outcome,
                                    decision=decision.model_dump(), searches=result.open_searches)
                        if item.get('disputed') and not (decision.outcome == 'already_reported'
                                                       and decision.finding_id == item['disputed']):
                            item['status'] = 'pending'
                            result.missing_context.append('Còn bằng chứng mâu thuẫn, cần người duyệt đối chiếu.')
                        # Only this task can replace its own findings; unrelated empty responses cannot retract them.
                        saved = result.model_dump()
                        prior = registry.get(decision.task_id, {}).get('result')
                        if prior and prior['issues'] and (item['status'] == 'pending' or decision.outcome != 'rejected'
                                                         or not decision.evidence_ids or not result.complete):
                            by_id = {i['finding_id']: i for i in [*prior['issues'], *saved['issues']]}
                            saved['issues'] = list(by_id.values())
                            saved['knowledge'] = list({r['rule_id']: r for r in prior['knowledge'] + saved['knowledge']}.values())
                        logger.log_node('verification_decision', 'end', unit_id=uid, details={
                            'task': decision.task_id, 'role': role, 'status': item['status'], 'outcome': decision.outcome,
                            'evidence': decision.evidence_ids, 'reference': decision.finding_id,
                            'handoff': item.get('handoff'), 'target': decision.target_anchor,
                            'target_reviewer': decision.target_reviewer or role,
                            'before': [i.get('finding_id') for i in (prior or {}).get('issues', [])],
                            'after': [i.get('finding_id') for i in saved['issues']]})
                        if item['status'] == 'pending' and result.followups:
                            children = verification_work(result.followups, uid, SPECIALIST_CLASSES)
                            item['children'] = sorted(set(item.get('children', [])) |
                                                      {c['task_id'] for c in children if c['task_id'] != decision.task_id})
                        registry[decision.task_id] = {'role': role, 'work': dict(item), 'result': saved}
                    if not result.work_decisions:
                        registry['review:' + role] = {'role': role, 'result': result.model_dump()}
                    self.cache.save(key, 'finding_registry', registry)
                    verification_work(result.followups, uid, SPECIALIST_CLASSES, work=work)
                    self.cache.save(key, 'verification_queue', list(work.values()))
                roles = tuple(role for role in SPECIALIST_CLASSES if any(
                    item['reviewer'] == role and item['status'] == 'pending' for item in work.values()))
            if failures:
                from agent.lifecycle import _is_transient_error
                if any(_is_transient_error(failure) for failure in failures.values()):
                    raise ConnectionError("Một specialist bị gián đoạn; kết quả các specialist hoàn tất đã được lưu.")
                if not results and not registry:
                    prompt, completion, calls = costs()
                    budget_failure = next((f for f in failures.values() if isinstance(f, AnalysisFailure)
                                           and f.code == 'review_budget_exceeded'), None)
                    diagnostics = '; '.join(f"{role}: {failure}" if isinstance(failure, AnalysisFailure)
                                            else f"{role}: {type(failure).__name__}" for role, failure in failures.items())
                    error = AnalysisFailure(budget_failure.code if budget_failure else "specialist_failed",
                                            budget_failure.message if budget_failure else diagnostics,
                                            token_usage=TokenUsage(prompt_tokens=prompt, completion_tokens=completion))
                    error.model_calls, error.processing_ms = calls, duration()
                    raise error
        knowledge = {r["rule_id"]: r for r in state.get("knowledge", [])}
        findings = {}
        unsupported = 0
        for entry in registry.values():
            role, result = entry['role'], AnalysisResult.model_validate(entry['result'])
            evidence = list(state.get("knowledge", [])) + result.knowledge
            valid = validate_issue_citations(result.issues, evidence,
                code_diffs={state['files'][0]['file_path']: state['diff']})
            unsupported += result.unsupported_count + len(result.issues) - len(valid)
            findings.setdefault(role, []).extend(issue.model_dump() for issue in valid)
            knowledge.update({r["rule_id"]: r for r in result.knowledge})
        merged = self.arbiter_deduplicate(**{role: findings.get(role, []) for role in SPECIALIST_CLASSES})
        kept_ids = set()
        for role, items in findings.items():
            for item in items:
                if not item.get('finding_id'):
                    continue
                target = next((candidate for candidate in merged
                    if candidate.get('finding_id') == item.get('finding_id')
                    or item.get('finding_id') in candidate.get('merged_finding_ids', [])), None)
                if target is not None:
                    kept = (target.get('reported_by') == role and target.get('finding_id') == item.get('finding_id')
                            and target.get('finding_id') not in kept_ids)
                    if kept:
                        kept_ids.add(target['finding_id'])
                    logger.log_arbitration(finding_id=item.get('finding_id'), target_id=target.get('finding_id'),
                        decision='keep' if kept else 'merge', role=role,
                        reason='validated_finding' if kept else target.get('merge_reason', 'equivalent_finding'))
        prompt, completion, calls = costs()
        pending_work = [item for item in work.values() if item['status'] == 'pending']

        def finished(role, result):
            own_pending = any(item['reviewer'] == role for item in pending_work)
            return not own_pending and not result.unsupported_count and not result.missing_context and (
                result.complete or (result.followups and role in result.checked_scope))

        return AnalysisResult(
            issues=[ReviewIssue.model_validate(i) for i in merged], knowledge=list(knowledge.values()),
            summary="\n".join(f"{role}: {result.summary}" for role, result in results.items()),
            token_usage=TokenUsage(prompt_tokens=prompt, completion_tokens=completion),
            complete=not failures and all(finished(role, r) for role, r in results.items()) and not unsupported and not pending_work,
            stop_reason=next((str(f) for f in failures.values() if isinstance(f, AnalysisFailure) and f.code == "review_budget_exceeded"), None),
            model_calls=calls,
            processing_ms=duration(),
            missing_context=list(dict.fromkeys(m for r in results.values() for m in r.missing_context)) + [item['question'] for item in pending_work] + [
                f"{role}: chưa hoàn tất ({failure.code if isinstance(failure, AnalysisFailure) else type(failure).__name__})"
                for role, failure in failures.items()],
            role_coverage={role: {'execution_status': 'completed', 'coverage_status': 'full' if finished(role, r) else 'partial',
                                  'cache_slot': slots[role],
                                  'evidence': {eid: shared_evidence[eid] for item in work.values() if item['reviewer'] == role
                                               for eid in [*item['evidence_ids'], *item.get('decision', {}).get('evidence_ids', [])]
                                               if eid in shared_evidence},
                                  'work': [item for item in work.values() if item['reviewer'] == role],
                                  'scope_reason': r.scope_reason, 'missing_context': r.missing_context,
                                  'out_of_scope':r.out_of_scope, 'checked_scope': r.checked_scope or [role]}
                           for role, r in results.items()} | {
                role: {'execution_status':'failed','coverage_status':'partial',
                       'error_code': getattr(failures[role], 'code', type(failures[role]).__name__),
                       'work': [item for item in work.values() if item['reviewer'] == role],
                       'missing_context':[str(failures[role]) if isinstance(failures[role], AnalysisFailure)
                                          else 'Specialist chưa tạo được kết quả hợp lệ.']}
                for role in failures} | {
                role: {'execution_status': 'completed', 'coverage_status': 'not_applicable',
                       'scope_reason': reason, 'work': [], 'missing_context': [],
                       'out_of_scope': [], 'checked_scope': [role]}
                for role, reason in skipped_roles.items()} | {
                role: {'execution_status': 'deferred', 'coverage_status': 'partial',
                       'work': [item for item in pending_work if item['reviewer'] == role],
                       'missing_context': [item['question'] for item in pending_work if item['reviewer'] == role]}
                for role in SPECIALIST_CLASSES if role not in results and role not in failures
                and any(item['reviewer'] == role for item in pending_work)},
            unsupported_count=unsupported, multi_agent_findings=findings)

    def run_specialist(self, parent_id: str, role: str, diff: str) -> list[dict[str, Any]]:
        """Run an individual specialist workflow with isolated SQLite checkpoint connection."""
        retriever = self.retriever.current()
        specialist_cls = SPECIALIST_CLASSES[role]
        specialist = specialist_cls(
            config=self.config,
            repo_root=self.repo_root,
            retriever=retriever,
            llm_engine=self._engine(role),
            memory_db_path=self.db_path,
            github_client=self.github_client,
        )

        saver = get_sqlite_checkpointer(self.db_path)
        try:
            workflow = ReviewWorkflow(
                analyzer=specialist,
                checkpointer=saver,
                config=self.config,
                repo_root=self.repo_root,
                retriever=retriever,
                github_client=self.github_client,
            )
            sub_thread_id = f"{parent_id}_{role}"
            res = workflow.start(diff, thread_id=sub_thread_id, require_human_review=False)
            if res.status != "completed":
                raise ValueError(f"{role} specialist stopped with status {res.status}")
            return res.issues
        finally:
            if hasattr(saver, "conn") and saver.conn:
                saver.conn.close()

    def run_multi_review(self, thread_id: str, diff: str) -> dict[str, Any]:
        """Fan-out to the configured specialists, then run Arbiter deduplication."""
        findings: dict[str, list[dict[str, Any]]] = {}
        saver = get_sqlite_checkpointer(self.db_path)
        saver.conn.close()

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                role: executor.submit(self.run_specialist, thread_id, role, diff)
                for role in SPECIALIST_CLASSES
            }
            for role, future in futures.items():
                findings[role] = future.result()

        merged = self.arbiter_deduplicate(**{role: findings.get(role, []) for role in SPECIALIST_CLASSES})

        from agent.conversation import SnapshotIndex

        code_diffs = {path: '\n'.join(lines) for path, lines in SnapshotIndex(diff).blocks.items()}
        active_issues = [ReviewIssue.model_validate(i) for i in merged]
        valid_issues = validate_issue_citations(active_issues, self.retriever.current().rules, code_diffs=code_diffs)

        return {
            "thread_id": thread_id,
            "security_findings": findings.get("security", []),
            "perf_findings": findings.get("perf", []),
            "style_findings": findings.get("style", []),
            "test_findings": findings.get("test", []),
            "merged_issues": [i.model_dump() for i in valid_issues],
            "status": "completed",
        }

    @staticmethod
    def arbiter_deduplicate(
        security: list[dict[str, Any]],
        perf: list[dict[str, Any]],
        style: list[dict[str, Any]],
        test: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Merge anchored equivalents; preserve distinct defects and legacy provenance."""
        all_findings = []
        for role, issues in (("security", security), ("perf", perf), ("style", style), ("test", test or [])):
            for issue in issues:
                item = dict(issue)
                item["reported_by"] = role
                item["supporting_roles"] = [role]
                all_findings.append(item)

        from agent.severity import severity_rank
        all_findings.sort(key=lambda x: severity_rank(x.get("severity", "minor")))

        deduped: list[dict[str, Any]] = []
        for cand in all_findings:
            f_path = cand.get("file_path")
            f_line = cand.get("line_number")
            is_dup = False
            for existing in deduped:
                a, b = rule_family(existing), rule_family(cand)
                same_category = bool(cand.get('category') and cand['category'] == existing.get('category'))
                same_anchor = bool(existing.get('code_evidence') and cand.get('code_evidence')
                    and existing.get('line_number') == f_line
                    and existing['code_evidence'][0].get('excerpt') == cand['code_evidence'][0].get('excerpt'))
                same_meaning = (
                    a == b if a and b else (
                        same_category and cand.get('category') != 'other'
                        and (same_anchor or SequenceMatcher(None, existing.get('description', '').casefold(), cand.get('description', '').casefold()).ratio() >= 0.85)
                    )
                )
                anchored_same = bool(same_meaning and same_anchor)
                if (
                    existing.get("file_path") == f_path
                    and existing.get('side', 'NEW') == cand.get('side', 'NEW')
                    and f_line is not None
                    and existing.get("line_number") is not None
                    and abs(existing["line_number"] - f_line) <= 2
                    and (anchored_same or (not existing.get('code_evidence') and not cand.get('code_evidence') and {c.get("rule_id") for c in existing.get("citations", [])}
                    & {c.get("rule_id") for c in cand.get("citations", [])}
                    and SequenceMatcher(None, existing.get("description", "").casefold(),
                                        cand.get("description", "").casefold()).ratio() >= 0.85))
                ):
                    existing['supporting_roles'] = sorted(set(existing.get('supporting_roles', [])) | set(cand.get('supporting_roles', [])))
                    existing['merged_finding_ids'] = list(dict.fromkeys([*existing.get('merged_finding_ids', []),
                        *([cand['finding_id']] if cand.get('finding_id') else [])]))
                    if anchored_same:
                        existing['merge_reason'] = 'same_code_anchor_and_rule_family' if a and a == b else 'same_code_anchor_and_category'
                    else:
                        existing['merge_reason'] = 'matching_rule_and_description'
                    known = {(c.get('rule_id'), c.get('url')) for c in existing.get('citations', [])}
                    existing.setdefault('citations', []).extend(c for c in cand.get('citations', []) if (c.get('rule_id'), c.get('url')) not in known)
                    is_dup = True
                    break
            if not is_dup:
                deduped.append(cand)

        return deduped
