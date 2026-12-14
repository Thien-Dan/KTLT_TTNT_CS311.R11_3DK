"""Strict review output contract and safe, machine-readable analysis failures."""

from typing import Literal

from pydantic import (
    BaseModel,
    Field,
    StrictBool,
    ValidationError,
    field_validator,
    model_validator,
)

from agent.review_work import (
    REVIEWER_FOR_CATEGORY,
    ReviewQuestion,
    VerificationResult,
    WorkDecision,
)
from agent.severity import Severity, normalize_severity
from agent.state import Citation, ReviewIssue, TokenUsage
from agent.structured_output import load_json

OUTPUT_CONTRACT = (
    "Mandatory final-output contract: write description, suggested_fix and summaries in Vietnamese; preserve code identifiers, file paths and rule IDs. "
    "Output ONE raw JSON object (no Markdown fences, no prose outside JSON) using this exact shape:\n"
    '{"final_answer":{"coverage_status":"full","issues":['
    '{"file_path":"path.py","side":"NEW","line_number":10,"anchor_excerpt":"exact changed line",'
    '"category":"logic","severity":"major","confidence":0.85,'
    '"description":"Mô tả ngắn lỗi và điều kiện kích hoạt",'
    '"suggested_fix":"Hướng dẫn sửa ngắn bằng tiếng Việt (luôn là chuỗi không rỗng)",'
    '"suggestion":null,"citations":["RULE_ID"]}]}}\n'
    "Rules:\n"
    "- Always include coverage_status (full or partial; never emit complete) and issues (use [] when clean).\n"
    "- checked_scope must explicitly name the reviewer domains actually inspected; never assume missing scope means all domains. "
    "followups is an optional array of {reviewer,question,evidence_ids:[]} for concrete concerns requiring another review task. "
    "Attach only evidence IDs actually supplied/read so the next reviewer can reuse those pages. "
    "Use reviewers from the supplied registry (default: security, perf for logic/performance, style for convention, test). "
    "Do not use out_of_scope prose as a work queue.\n"
    "- The backend manages task IDs and task state. Never output task_id or work_decisions. "
    "Return the corrected set of findings for your scope, not the earlier candidates. "
    "Do not report compliant code, praise or a request to investigate as a confirmed issue.\n"
    "- suggested_fix is ALWAYS a non-empty Vietnamese string. suggestion is OPTIONAL (null, or exact single-line NEW replacement code with indentation and no fences).\n"
    "- category: logic, security, performance, convention, test, or other. severity: critical, major, minor, or nit. confidence: finite float 0..1.\n"
    "- side=NEW for added lines (+N|), side=OLD for deleted lines (-N|). Copy anchor_excerpt verbatim from the numbered changed line (without +/-N|).\n"
    "- Report only real defects caused by the changed lines; skip cosmetic lint (line length, import order) and speculative warnings. Keep at most 3 highest-impact issues per unit.\n"
    "- citations: array of rule_id strings already shown in Retrieved standards (server fills metadata). Only category=convention requires a retrieved rule_id; other categories may use citations=[] when grounded in changed code. Never cite checklists/ADRs as convention proof or invent rule IDs.\n"
    "- Use coverage_status=full with issues=[] when your assigned domain has no material defect. Use partial with specific missing_context (array of strings) only when concrete unavailable evidence blocks a verdict. out_of_scope must be an array of strings (never objects); never put cross-domain notes in missing_context."
)

MODE_CONTRACTS = {
    'scan': 'MODE=scan. Propose candidates/followups and explicitly list inspected domains in checked_scope. '
            'No verification task is assigned. Do not output verification or work_decisions; do not invent task IDs. '
            'Example clean result: {"final_answer":{"coverage_status":"full","issues":[],"checked_scope":["security","perf","style","test"],"followups":[]}}.',
    'review': 'MODE=review. No verification task is assigned. Return findings and followups within your scope. '
              'Do not output verification or work_decisions. Example clean result: '
              '{"final_answer":{"coverage_status":"full","issues":[],"followups":[]}}.',
    'verify': 'MODE=verify. Exactly one current concern is assigned. Return verification:{outcome,reason,evidence_ids}. '
              'confirmed means a demonstrated defect and requires a nonempty issues array for your role. '
              'Every other outcome requires issues=[]. A successful check disproving a concern is rejected. '
              'Use unresolved for insufficient evidence. '
              'For the same defect already listed use already_reported. For contrary evidence on that exact defect use contested. '
              'Both require the supplied finding_id, target_path and signed target_anchor. To request verification in another '
              'changed unit or by another role use redirected with target_path, signed target_anchor and target_reviewer. '
              'Choose perf for runtime correctness and caller contracts, test for test coverage, security for authorization, '
              'style for conventions. A correct local caller does not disprove a defect in another caller. '
              'For a role change within this unit cite its diff ID. These three outcomes require a supplied '
              'diff or source ID covering the target line and issues=[]. Contested needs independent contrary evidence. '
              'Explain the connection in reason. Leave unused reference fields empty. '
              'Confirmed/rejected require evidence IDs actually supplied/read. Do not output task_id or work_decisions. '
              'Example shape: {"final_answer":{"coverage_status":"partial","issues":[],"verification":'
              '{"outcome":"unresolved","reason":"Thiếu nguồn cần đối chiếu","evidence_ids":[]}}}.',
}


def review_output_contract(mode):
    return OUTPUT_CONTRACT + '\n' + MODE_CONTRACTS[mode]


def read_schema(tools):
    fields = {'action': {'type': 'string', 'enum': [*tools, 'finish_review']},
              'arguments_json': {'type': 'string'},
              'goal': {'type': 'string', 'enum': ['example', 'absence', 'all']}}
    return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}


def final_schema(mode, reviewers=None, *, reconciling=False, has_references=False):
    """Only constrain synthesis. Intermediate read actions use the dispatcher schemas."""
    def obj(**fields):
        return {'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}

    def array(items):
        return {'type': 'array', 'items': items}

    string = {'type': 'string'}
    strings = array(string)
    roles = sorted(set(REVIEWER_FOR_CATEGORY.values() if reviewers is None else reviewers))
    question = obj(reviewer={'type': 'string', 'enum': roles},
                   question=string, evidence_ids=strings)
    issue = obj(file_path=string, side={'type': 'string', 'enum': ['NEW', 'OLD']},
                line_number={'type': 'integer', 'minimum': 1}, anchor_excerpt=string,
                severity={'type': 'string', 'enum': ['critical', 'major', 'minor', 'nit']},
                category={'type': 'string', 'enum': OutputIssue.model_json_schema()['properties']['category']['enum']},
                confidence={'type': 'number', 'minimum': 0, 'maximum': 1}, description=string,
                suggested_fix=string, suggestion=string, citations=strings, assumptions=strings)
    fields = {'coverage_status': {'type': 'string', 'enum': ['full', 'partial']}, 'issues': array(issue),
              'checked_scope': strings, 'missing_context': strings, 'followups': array(question), 'out_of_scope': strings}
    if mode == 'verify':
        outcomes = VerificationResult.model_json_schema()['properties']['outcome']['enum']
        if not has_references:
            outcomes = [value for value in outcomes if value not in ('already_reported', 'contested')]
        if reconciling:
            outcomes = [value for value in outcomes if value not in ('redirected', 'contested')]
        fields['verification'] = obj(outcome={'type': 'string', 'enum': outcomes}, reason=string,
                                     evidence_ids=strings, finding_id=string, target_path=string, target_anchor=string,
                                     target_reviewer={'type': 'string', 'enum': [''] if reconciling else ['', *roles]})
    return obj(final_answer=obj(**fields))


class AnalysisFailure(ValueError):
    """Public diagnostics contain no raw model/provider response or credentials."""

    def __init__(self, code, message, *, token_usage=None):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.token_usage = (token_usage or TokenUsage()).model_copy(deep=True)


class OutputIssue(ReviewIssue):
    """Do not fill missing model fields with the permissive UI/legacy defaults."""

    file_path: str = Field(min_length=1)
    line_number: int = Field(ge=1, strict=True)
    severity: Severity
    confidence: float = Field(ge=0, le=1, strict=True, allow_inf_nan=False)
    category: Literal['logic', 'security', 'performance', 'convention', 'test', 'other']

    @field_validator('category', mode='before')
    @classmethod
    def migrate_category(cls, value):
        return {'style': 'convention', 'clean_code': 'convention'}.get(value, value) if isinstance(value, str) else value
    description: str = Field(min_length=1)
    suggested_fix: str = Field(min_length=1)
    citations: list[Citation]
    anchor_excerpt: str | None = Field(default=None, max_length=16000, exclude=True)
    unverified_citations: bool = Field(default=False, exclude=True)

    @field_validator('suggestion', mode='before')
    @classmethod
    def empty_suggestion(cls, value):
        return None if value == '' else value

    @field_validator('severity',mode='before')
    @classmethod
    def normalize_case(cls, value):
        return normalize_severity(value)


class StructuredReview(BaseModel):
    legacy_complete: StrictBool | None = Field(default=None, validation_alias='complete', exclude=True)
    issues: list[OutputIssue]
    missing_context: list[str] = Field(default_factory=list, max_length=30)
    checked_scope: list[str] = Field(default_factory=list, max_length=30)
    coverage_status: Literal['full', 'partial', 'not_applicable'] | None = None
    scope_reason: str = ''
    out_of_scope: list[str] = Field(default_factory=list,max_length=10)
    followups: list[ReviewQuestion] = Field(default_factory=list, max_length=12)
    work_decisions: list[WorkDecision] = Field(default_factory=list, max_length=20)
    verification: VerificationResult | None = None

    @property
    def complete(self):
        return self.coverage_status in ('full', 'not_applicable')

    @model_validator(mode='after')
    def normalize_coverage(self):
        if self.coverage_status is None:
            if self.legacy_complete is None:
                raise ValueError('Thiếu coverage_status')
            self.coverage_status = 'full' if self.legacy_complete else 'partial'
        if self.coverage_status == 'not_applicable' and (self.issues or not self.checked_scope or not self.scope_reason.strip()):
            raise ValueError('Không áp dụng phải có phạm vi và lý do, không được chứa finding')
        if (self.legacy_complete is False or self.missing_context or self.followups
                or any(item.outcome == 'unresolved' for item in self.work_decisions)
                or (self.verification is not None and self.verification.outcome == 'unresolved')):
            self.coverage_status = 'partial'
        return self


def _resolve_rule_references(payload, knowledge):
    """Expand short references only from standards actually shown in this turn."""
    if not isinstance(payload, dict) or not isinstance(payload.get('issues'), list):
        return
    catalog = {rule['rule_id']: rule for rule in knowledge if rule.get('rule_id')}
    for issue in payload['issues']:
        if not isinstance(issue, dict) or not isinstance(issue.get('citations'), list):
            continue
        citations = []
        for citation in issue['citations']:
            if isinstance(citation, str):
                rule_id = citation
            elif isinstance(citation, dict) and isinstance(citation.get('rule_id'), str):
                rule_id = citation['rule_id']
                rule = catalog.get(rule_id)
                if set(citation) != {'rule_id'} and (
                    not rule or any(citation.get(key) != rule.get(key) for key in ('standard', 'title', 'excerpt', 'url'))
                ):
                    continue
            else:
                # Source locations and malformed citations do not substantiate an issue.
                continue
            if rule_id in catalog:
                rule = catalog[rule_id]
                if rule.get('content_kind') != 'project_context':
                    citations.append({key: rule.get(key) for key in ('rule_id', 'standard', 'title', 'excerpt', 'url')})
        issue['unverified_citations'] = len(citations) != len(issue['citations'])
        issue['citations'] = citations


def parse_review_output(text: str, *, knowledge=None, mode=None) -> StructuredReview:
    """Accept raw or fenced JSON, never infer a clean review from malformed text."""
    try:
        data = load_json(text)
    except (ValueError, TypeError):
        raise AnalysisFailure('invalid_review_json', 'Cần đúng một kết quả JSON hợp lệ có coverage_status và issues.') from None
    candidates = [data]
    if knowledge is not None:
        _resolve_rule_references(candidates[0], knowledge)
    try:
        parsed = StructuredReview.model_validate(candidates[0])
    except ValidationError as exc:
        diagnostics = []
        # Expose known contract diagnostics, never model values or arbitrary validator messages.
        coverage_hints = {
            'Value error, Thiếu coverage_status': 'Thiếu coverage_status.',
            'Value error, Không áp dụng phải có phạm vi và lý do, không được chứa finding':
                'not_applicable yêu cầu issues=[], checked_scope không rỗng và scope_reason cụ thể.',
        }
        for error in exc.errors(include_input=False, include_context=False)[:6]:
            hint = coverage_hints.get(error['msg'])
            if hint:
                diagnostics.append('coverage: ' + hint)
            else:
                location = '.'.join(map(str, error['loc'])) or 'final_answer'
                diagnostics.append(f"{location}: {error['type']}")
                if error['loc'] and error['loc'][-1] == 'severity':
                    diagnostics.append('severity chỉ nhận critical/major/minor/nit.')
        if any('citations' in error['loc'] for error in exc.errors(include_input=False, include_context=False)):
            diagnostics.append('citations là mảng mã quy tắc đã tra cứu, không dùng đường dẫn hoặc số dòng thay cho mã.')
        if any('out_of_scope' in error['loc'] for error in exc.errors(include_input=False, include_context=False)):
            diagnostics.append('out_of_scope phải là mảng chuỗi; mỗi ghi chú là một chuỗi, không phải object. Không có ghi chú thì dùng [].')
        if any('suggested_fix' in error['loc'] for error in exc.errors(include_input=False, include_context=False)):
            diagnostics.append('suggested_fix phải là chuỗi không rỗng bằng tiếng Việt; dùng suggestion (null hoặc chuỗi) cho mã thay thế.')
        if any(error['loc'] == ('issues',) for error in exc.errors(include_input=False, include_context=False)):
            diagnostics.append('luôn phải có mảng issues (dùng [] nếu không có lỗi).')
        raise AnalysisFailure("invalid_review_schema", 'Kết quả review sai schema: ' + '; '.join(diagnostics)
                              + ' Sửa đúng trường được nêu, giữ nguồn đã xác minh.') from None
    if mode is not None:
        if parsed.work_decisions:
            raise AnalysisFailure('invalid_review_mode', 'Backend quản lý task ID; bỏ work_decisions. ' + MODE_CONTRACTS[mode])
        if mode != 'verify' and parsed.verification is not None:
            raise AnalysisFailure('invalid_review_mode', 'Không có công việc kiểm chứng được giao; bỏ verification. ' + MODE_CONTRACTS[mode])
        if mode == 'verify' and parsed.verification is None:
            raise AnalysisFailure('invalid_review_mode', 'Cần verification cho đúng concern hiện tại. ' + MODE_CONTRACTS[mode])
    return parsed
