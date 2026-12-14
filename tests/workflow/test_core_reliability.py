"""Regression contracts for review coverage, routing and grounded execution."""

import json
from dataclasses import replace
from hashlib import sha256

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from agent.config import AgentConfig
from agent.state import ReviewIssue, TokenUsage
from agent.workflow import AnalysisResult, ReviewWorkflow


def patch(path="sample.py", lines=2):
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n--- /dev/null\n"
            f"+++ b/{path}\n@@ -0,0 +1,{lines} @@\n" + "+value = 1\n" * lines)


def test_partial_analysis_is_attempted_but_not_completed():
    workflow = ReviewWorkflow(analyzer=lambda _: AnalysisResult(complete=False),
                              retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(patch(), require_human_review=False)
    assert result.status == "incomplete"
    assert result.completed_files == []
    assert result.attempted_files == ["sample.py"]
    assert result.file_coverage["sample.py"]["coverage_status"] == "partial"
    assert result.file_coverage["sample.py"]["missing_context"]


def test_large_patch_is_split_without_losing_changed_lines():
    seen = []
    def analyze(state):
        seen.append(state["diff"])
        return AnalysisResult()

    workflow = ReviewWorkflow(analyzer=analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(patch(lines=1600), require_human_review=False)
    assert result.status == "completed" and result.completed_files == ["sample.py"]
    assert len(seen) > 1
    assert sum(sum(line == "+value = 1" for line in block.splitlines()) for block in seen) == 1600
    assert result.total_files == 1


def test_review_output_partial_keeps_specific_missing_context():
    from agent.review_output import parse_review_output
    parsed = parse_review_output(json.dumps({"complete": False, "issues": [],
        "missing_context": ["Thiếu caller của hàm search"], "checked_scope": ["security"]}))
    assert parsed.missing_context == ["Thiếu caller của hàm search"]


def clean_final(messages):
    return json.dumps({'final_answer': {'complete': True, 'issues': []}}), TokenUsage(prompt_tokens=5, completion_tokens=2)


def test_partial_retry_keeps_full_units_and_replaces_partial_costs(tmp_path):
    from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
    counts = {role: 0 for role in SPECIALIST_CLASSES}
    def engine(role):
        def invoke(messages):
            counts[role] += 1
            return json.dumps({'final_answer': {'complete': not (role == 'style' and counts[role] == 1),
                'issues': [], 'missing_context': ['Cần kiểm tra lại kiểu'] if role == 'style' and counts[role] == 1 else []}}), TokenUsage(prompt_tokens=5, completion_tokens=2)
        return invoke
    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path / 'logs'))
    orch = MultiAgentOrchestrator(config=config, db_path=str(tmp_path/'roles.db'), llm_engines={r: engine(r) for r in counts})
    workflow = ReviewWorkflow(analyzer=orch.analyze, retriever=lambda *_: [], checkpointer=InMemorySaver())
    result = workflow.start(patch(), thread_id='partial', require_human_review=False)
    assert result.status == 'incomplete' and result.attempted_files == ['sample.py']
    retried = workflow.retry_incomplete('partial')
    assert retried.status == 'completed' and retried.completed_files == ['sample.py']
    assert counts == {'security': 1, 'perf': 1, 'style': 2, 'test': 1}
    state = workflow.graph.get_state(workflow._config('partial')).values
    assert state['token_usage']['total_tokens'] == 35 and state['model_call_count'] == 5


def test_transient_role_resume_reuses_successes_after_orchestrator_recreation(tmp_path):
    from agent.multi_graph import SPECIALIST_CLASSES, MultiAgentOrchestrator
    counts = {role: 0 for role in SPECIALIST_CLASSES}
    def engine(role):
        def invoke(messages):
            counts[role] += 1
            if role == 'style' and counts[role] == 1:
                raise TimeoutError('injected')
            return clean_final(messages)
        return invoke
    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'logs'))
    kwargs = {'config': config, 'db_path': str(tmp_path/'roles.db'), 'llm_engines': {r: engine(r) for r in counts}}
    workflow = ReviewWorkflow(analyzer=MultiAgentOrchestrator(**kwargs).analyze, checkpointer=InMemorySaver(), retriever=lambda *_: [])
    assert workflow.start(patch(), thread_id='resume', require_human_review=False).status == 'paused'
    workflow.analyzer = MultiAgentOrchestrator(**kwargs).analyze
    # The graph binds the initial analyzer, so recreate with the same saver.
    workflow = ReviewWorkflow(analyzer=workflow.analyzer, checkpointer=workflow.checkpointer, retriever=lambda *_: [])
    assert workflow.resume_processing('resume').status == 'completed'
    assert counts == {'security': 1, 'perf': 1, 'style': 2, 'test': 1}


def test_retry_only_partial_file_and_invalidates_old_decision():
    counts = {}
    def analyze(state):
        path = state['files'][0]['file_path']
        counts[path] = counts.get(path, 0) + 1
        return AnalysisResult(complete=path == 'full.py' or counts[path] > 1)
    workflow = ReviewWorkflow(analyzer=analyze, checkpointer=InMemorySaver(), retriever=lambda *_: [])
    assert workflow.start(patch('full.py')+patch('partial.py'), thread_id='retry', require_human_review=False).status == 'incomplete'
    assert workflow.retry_incomplete('retry').status == 'completed'
    assert counts == {'full.py': 1, 'partial.py': 2}


def test_source_context_stays_at_selected_sha_and_blocks_secrets():
    from agent.conversation import SnapshotIndex
    from agent.source_context import SnapshotSource
    calls = []
    class Client:
        async def get_file_content(self, owner, repo, path, ref):
            calls.append((owner, repo, path, ref))
            return 'def caller():\n    return search()\n'
    sha = 'a'*40
    source = SnapshotSource(SnapshotIndex(patch()), 'snapshot', target={'owner': 'team', 'repo': 'repo', 'head_sha': sha}, client=Client())
    page = source.read('caller.py')
    assert page['kind'] == 'source' and page['revision'] == sha
    assert calls == [('team', 'repo', 'caller.py', sha)]
    source.read('caller.py')
    assert len(calls) == 1
    for path in ('../secret.py', '/etc/passwd', '.env', 'a\\b.py'):
        with pytest.raises(ValueError):
            source.read(path)


def test_code_anchor_rejects_bound_query_and_foreign_line():
    from agent.finding_evidence import anchor_finding
    from tools.rag_tools import KnowledgeRetrieverTool
    rule = KnowledgeRetrieverTool().lookup('CWE-89')
    diff = patch().replace('+value = 1\n+value = 1', '+def get(db, name):\n+    return db.execute("SELECT * FROM users WHERE name = ?", (name,))')
    issue = ReviewIssue(confidence=0.8, file_path='sample.py', line_number=2, description='SQL injection', citations=[rule])
    assert anchor_finding(issue, diff, 'sample.py')[0] is None
    assert anchor_finding(issue.model_copy(update={'line_number': 999}), diff, 'sample.py')[0] is None


def test_same_source_citation_cannot_support_fabricated_correction(tmp_path):
    from agent.conversation import ConversationAgent
    responses = []
    def llm(messages):
        responses.append(messages)
        return json.dumps({'final_answer': {'answer': 'Tôi đã nhầm. Câu đúng.',
            'citation_ids': ['review:summary'], 'correction': {'previous_quote': 'Tệp này có SQL injection', 'corrected_statement': 'Câu đúng.'}}}), TokenUsage()
    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'logs'))
    review = {'status': 'draft', 'summary': 'Chưa phân tích', 'issues': [], 'skipped_files': []}
    from agent.review_output import AnalysisFailure
    with pytest.raises(AnalysisFailure):
        ConversationAgent(config=config, llm_engine=llm).answer(
            snapshot={'diff': patch(), 'sha256': sha256(patch().encode()).hexdigest(), 'source': {}},
            review=review, question='Bạn có chắc không?', history=[{'message': 'Hỏi', 'answer': {'answer': 'Tệp dùng bound parameters.'}}],
            turn_id='correction', cancelled=lambda: False, progress=lambda _: None)
    assert len(responses) == 2


def test_runtime_budget_rejects_before_additional_provider_call():
    from agent.review_output import AnalysisFailure
    from agent.runtime_budget import RuntimeBudget
    config = replace(AgentConfig(), max_review_model_calls=1)
    budget = RuntimeBudget(config)
    budget.invoke(clean_final, [])
    with pytest.raises(AnalysisFailure, match='review_budget_exceeded'):
        budget.invoke(lambda _: pytest.fail('No second API call'), [])


def test_human_edits_use_stable_identity_and_default_does_not_publish():
    from agent.workflow import HumanDecision, apply_human_decision
    assert not HumanDecision(action='approve').publish_to_github
    issues = [{'finding_id':'one', 'description':'Một', 'severity':'warning'}, {'finding_id':'two', 'description':'Hai', 'severity':'warning'}]
    result = apply_human_decision(issues, HumanDecision(action='edit', updates=[{'finding_id':'two', 'description':'Đã sửa'}]))
    assert result[1]['description'] == 'Đã sửa'
    with pytest.raises(ValueError):
        apply_human_decision(issues, HumanDecision(action='edit', updates=[{'finding_id':'two', 'index':0, 'dismiss':True}]))


def test_pause_before_tool_and_resume_keeps_spent_usage(tmp_path):
    import threading

    from agent.config import AgentConfig
    pause = threading.Event()
    calls = []
    def engine(messages):
        calls.append(messages)
        if len(calls) == 1:
            pause.set()
            return json.dumps({'action':'git_diff_extractor','action_input':{}}), TokenUsage(prompt_tokens=5, completion_tokens=2)
        return clean_final(messages)
    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'logs'))
    workflow = ReviewWorkflow(config=config, llm_engine=engine, checkpointer=InMemorySaver(), retriever=lambda *_: [])
    assert workflow.start(patch(), thread_id='pause', require_human_review=False, pause_signal=pause.is_set).status == 'paused'
    assert len(calls) == 1
    assert workflow.resume_processing('pause').status == 'completed'
    state = workflow.graph.get_state(workflow._config('pause')).values
    assert state['token_usage']['total_tokens'] == 14 and state['model_call_count'] == 2


def test_api_roundtrip_exposes_coverage_and_retries_only_missing(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.session_service import ReviewSessionService
    from backend.api.deps import get_session_service
    from backend.api.routes_review import router
    attempts = []
    def analyze(state):
        attempts.append(state['files'][0]['file_path'])
        return AnalysisResult(complete=len(attempts) > 1)
    service = ReviewSessionService(tmp_path/'api.db', analyzer=analyze,
        config=AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'logs')))
    app = FastAPI()
    app.include_router(router, prefix='/api/v1')
    app.dependency_overrides[get_session_service] = lambda: service
    try:
        service.start(patch(), thread_id='api')
        service.wait_for_idle('api', timeout=15)
        with TestClient(app) as client:
            data = client.get('/api/v1/reviews/api').json()
            assert data['attempted_files'] == ['sample.py'] and not data['completed_files'], data
            assert data['file_coverage']['sample.py']['coverage_status'] == 'partial'
            assert client.post('/api/v1/reviews/api/retry-missing').status_code == 200
            service.wait_for_idle('api', timeout=15)
            assert client.get('/api/v1/reviews/api').json()['completed_files'] == ['sample.py']
    finally:
        service.close()


def test_explicit_not_applicable_requires_reason_and_scope():
    from agent.review_output import AnalysisFailure, parse_review_output
    with pytest.raises(AnalysisFailure):
        parse_review_output(json.dumps({'complete':True,'issues':[],'coverage_status':'not_applicable'}))
    value = parse_review_output(json.dumps({'complete':True,'issues':[],'coverage_status':'not_applicable',
        'checked_scope':['performance'],'scope_reason':'Chỉ sửa chú thích, đã kiểm tra phần thay đổi.'}))
    assert value.coverage_status == 'not_applicable'


def test_arbiter_merges_anchored_aliases_but_preserves_different_defect():
    from agent.multi_graph import MultiAgentOrchestrator
    anchor = [{'excerpt':'db.execute(query)'}]
    first = {'category': 'other', 'confidence': 0.8, 'finding_id':'one','file_path':'x.py','line_number':2,'severity':'critical',
             'description':'SQL nội suy','code_evidence':anchor,'citations':[{'rule_id':'CWE-89'}]}
    alias = {**first,'finding_id':'two','description':'Không ràng buộc tham số trong truy vấn', 'citations':[{'rule_id':'OWASP-CS:SQLi'}]}
    distinct = {**first,'finding_id':'three','description':'Thiếu tài liệu', 'citations':[{'rule_id':'DOC:public-api'}]}
    rows = MultiAgentOrchestrator.arbiter_deduplicate([first], [alias], [distinct])
    assert len(rows) == 2
    merged = next(row for row in rows if row.get('merged_finding_ids'))
    assert merged['merged_finding_ids'] == ['two'] and set(merged['supporting_roles']) == {'security','perf'}


def test_decision_rejects_stale_review_revision():
    from tools.rag_tools import KnowledgeRetrieverTool
    rule = KnowledgeRetrieverTool().lookup('PEP484')
    workflow = ReviewWorkflow(checkpointer=InMemorySaver(), retriever=lambda *_: [rule],
        analyzer=lambda _: AnalysisResult(issues=[ReviewIssue(confidence=0.8, file_path='sample.py',line_number=1,
            description='Thiếu kiểu',citations=[rule])]))
    result = workflow.start(patch(), thread_id='revision')
    assert result.status == 'awaiting_review'
    with pytest.raises(ValueError, match='Kết quả đã thay đổi'):
        workflow.resume('revision', {'action':'approve','expected_revision':result.review_revision - 1})
    assert workflow.is_awaiting_review('revision')


def test_cache_delete_is_scoped_to_thread(tmp_path):
    from agent.specialist_cache import SpecialistCache
    cache = SpecialistCache(tmp_path/'cache.db')
    for key in ('one','two'):
        cache.register(key, key)
        cache.save(key, 'style', {'complete':True})
        cache.attempt(key, 'style', TokenUsage(prompt_tokens=1), 1)
    cache.delete_thread('one')
    assert cache.get('one','style') is None and cache.costs('one') == (0,0,0)
    assert cache.get('two','style') == {'complete':True}


def test_pinned_tree_and_search_are_bounded_and_do_not_claim_repo_wide_scan():
    from agent.conversation import SnapshotIndex
    from agent.source_context import SnapshotSource
    refs = []
    class Client:
        async def get_tree(self, owner, repo, sha):
            refs.append(sha)
            return {'tree':[{'type':'blob','path':name} for name in ('caller.py','.env','second.py')], 'truncated':True}
        async def get_file_content(self, owner, repo, path, ref):
            refs.append(ref)
            return '\n'.join('search()  # '+ 'x'*1000 for _ in range(100))
    sha = 'a'*40
    source = SnapshotSource(SnapshotIndex(patch()), 'snapshot', target={'owner':'team','repo':'project','head_sha':sha}, client=Client())
    tree = source.list_files()
    assert tree['files'] == ['caller.py','second.py'] and tree['truncated']
    result = source.find('search', ['caller.py','second.py'])
    assert len(json.dumps(result, ensure_ascii=False)) <= 6500
    assert result['truncated'] and result['searched_files'] == ['caller.py']
    assert set(refs) == {sha}


def test_arbiter_does_not_merge_distinct_anchored_sql_sinks():
    from agent.multi_graph import MultiAgentOrchestrator
    first = {'category': 'other', 'confidence': 0.8, 'file_path':'x.py','line_number':2,'severity':'critical','description':'SQL injection',
             'citations':[{'rule_id':'CWE-89'}], 'code_evidence':[{'excerpt':'db.execute(query1)'}]}
    second = {**first,'line_number':3,'code_evidence':[{'excerpt':'db.execute(query2)'}]}
    assert len(MultiAgentOrchestrator.arbiter_deduplicate([first],[second],[])) == 2


def test_node_trace_records_unit_identity_without_code_payload(tmp_path):
    config = AgentConfig(api_key='', console_log=False, log_dir=str(tmp_path/'logs'))
    workflow = ReviewWorkflow(config=config, analyzer=lambda _: AnalysisResult(), checkpointer=InMemorySaver(), retriever=lambda *_: [])
    assert workflow.start(patch(), thread_id='nodes', require_human_review=False).status == 'completed'
    records = [json.loads(line) for line in (tmp_path/'logs/graph_nodes.jsonl').read_text(encoding='utf-8').splitlines()]
    assert {'extract_diff','compress_context','rag_lookup','analyze_code','generate_report'} <= {row['node'] for row in records}
    assert any(row['node']=='analyze_code' and row['unit_id'] for row in records)
    assert all('thought' not in row and 'code' not in row and row['duration_ms'] >= 0 for row in records)


def test_resume_rejects_catalog_change_even_when_next_node_is_analysis():
    from tools.rag_tools import KnowledgeRetrieverTool
    engine = KnowledgeRetrieverTool()
    seen = []
    workflow = ReviewWorkflow(analyzer=lambda state: seen.append(state) or AnalysisResult(),
        retriever=engine, checkpointer=InMemorySaver())
    assert workflow.start(patch(), thread_id='catalog', pause_signal=lambda state: state.get('status')=='retrieved').status == 'paused'
    engine.catalog.fingerprint = 'changed-after-rag-node'
    result = workflow.resume_processing('catalog')
    assert result.status == 'failed' and 'Kho tri thức đã thay đổi' in result.error
    assert seen == []
