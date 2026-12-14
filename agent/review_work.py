"""Typed verification work; observations are not confirmed findings."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

REVIEWER_FOR_CATEGORY = {
    'security': 'security', 'performance': 'perf', 'logic': 'perf',
    'convention': 'style', 'style': 'style', 'test': 'test',
}


class ReviewQuestion(BaseModel):
    model_config = ConfigDict(extra='forbid')

    reviewer: str = Field(min_length=1, max_length=40)
    question: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=20)

    @field_validator('question')
    @classmethod
    def nonempty_question(cls, value):
        if not value.strip():
            raise ValueError('Câu hỏi không được chỉ chứa khoảng trắng.')
        return value.strip()


class VerificationResult(BaseModel):
    model_config = ConfigDict(extra='forbid')

    outcome: Literal['confirmed', 'rejected', 'unresolved', 'already_reported', 'redirected', 'contested']
    finding_id: str = Field(default='', max_length=96)
    target_path: str = Field(default='', max_length=2048)
    target_anchor: str = Field(default='', max_length=24)
    target_reviewer: str = Field(default='', max_length=40)
    reason: str = Field(min_length=1, max_length=2000)
    evidence_ids: list[str] = Field(default_factory=list, max_length=20)


class WorkDecision(VerificationResult):
    """Backend-owned binding; models return VerificationResult without task IDs."""

    task_id: str = Field(min_length=1, max_length=64)


def covers_anchor(page, path, anchor):
    if page.get('file_path') != path or page.get('truncated'):
        return False
    if page.get('kind') == 'source':
        return any(f"+{row['line']}" == anchor for row in page.get('lines', []))
    return page.get('kind') == 'diff' and any(
        anchor in (f"+{row.get('new_line')}", f"-{row.get('old_line')}") for row in page.get('lines', []))


def check_reference(decision, known, owners, current, role, evidence, reviewers=None):
    """Bind cross-unit decisions to supplied findings and parser-owned coordinates only."""
    if decision.target_reviewer and (decision.outcome != 'redirected' or decision.target_reviewer not in (
            reviewers if reviewers is not None else REVIEWER_FOR_CATEGORY.values())):
        raise ValueError('Invalid target reviewer')
    if decision.outcome not in ('already_reported', 'redirected', 'contested'):
        if decision.finding_id or decision.target_path or decision.target_anchor:
            raise ValueError('Unexpected reference')
        return
    target = owners.get(decision.target_path, {}).get(decision.target_anchor)

    local_transfer = decision.outcome == 'redirected' and target == current and (
        decision.target_reviewer and decision.target_reviewer != role)
    if not target or not ((local_transfer and 'diff:' + current in decision.evidence_ids)
                          or any(covers_anchor(evidence.get(eid, {}), decision.target_path, decision.target_anchor)
                                 for eid in decision.evidence_ids)):
        raise ValueError('Missing owner or source evidence')
    if decision.outcome == 'redirected':
        if decision.finding_id or (target == current and not local_transfer):
            raise ValueError('Invalid handoff')
        return
    item = known.get(decision.finding_id)
    if not item or item['origin_unit_id'] != target or item['anchor'] != decision.target_anchor or (
            item['file_path'] != decision.target_path or REVIEWER_FOR_CATEGORY.get(item['category']) != role):
        raise ValueError('Unrelated finding')
    if decision.outcome == 'contested' and not any(
            eid != item.get('evidence_id') and eid in evidence for eid in decision.evidence_ids):
        raise ValueError('A prior finding alone cannot contradict itself')


def verification_work(questions, unit_id, reviewers, *, work=None):
    """Stable IDs make repeated requests idempotent within one immutable unit."""
    if work is None:
        work = {}
    for value in questions:
        question = ReviewQuestion.model_validate(value)
        if question.reviewer not in reviewers:
            raise ValueError('Reviewer yêu cầu không nằm trong registry hiện tại.')
        values = question.model_dump()
        values['evidence_ids'] = sorted(set(values['evidence_ids']))
        # Evidence can arrive through several handoffs for the same question.
        payload = {'unit_id': unit_id, 'reviewer': question.reviewer,
                   'question': ' '.join(question.question.split()).removesuffix('?').rstrip()}
        identity = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
        if identity in work:
            prior = work[identity]
            new_ids = set(values['evidence_ids']) - set(prior['evidence_ids'])
            if new_ids:
                prior['evidence_ids'] = sorted(set(prior['evidence_ids']) | new_ids)
                prior['status'] = 'pending'
            continue
        work[identity] = {'task_id': identity, 'unit_id': unit_id, **values, 'status': 'pending'}
    return list(work.values())
