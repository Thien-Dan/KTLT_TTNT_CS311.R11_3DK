"""Code retrieval uses syntax and metadata instead of regex-to-rule shortcuts."""

from rag.query import build_code_query
from rag.retriever import KnowledgeRetrieverTool


def patch(code):
    lines = code.splitlines()
    return ('diff --git a/example.py b/example.py\n--- /dev/null\n+++ b/example.py\n'
            f'@@ -0,0 +1,{len(lines)} @@\n' + ''.join('+' + line + '\n' for line in lines))


def test_aliases_and_multiline_calls_reach_the_syntax_query():
    query = build_code_query(patch('from pickle import loads as decode\nvalue = decode(\n    payload\n)'))
    assert 'ImportFrom' in query.structure and 'decode' in query.structure and 'Call' in query.structure
    assert query.rule_ids == ()


def test_removed_code_cannot_select_rules_for_the_head():
    diff = ('diff --git a/example.py b/example.py\n--- a/example.py\n+++ b/example.py\n'
            '@@ -1,2 +1 @@\n-for user in users:\n-    db.query(user.id)\n+result = cached\n')
    query = build_code_query(diff)
    assert 'db.query' not in query.text and 'For(' not in query.structure


def test_incomplete_code_remains_text_without_inventing_ast_or_rule_ids():
    query = build_code_query('return calculate(')
    assert query.text == 'return calculate(' and query.rule_ids == ()


def test_retrieval_is_bounded_and_respects_language_and_path():
    sources = KnowledgeRetrieverTool().retrieve_for_diff(patch('def total(price: int):\n    return price'),
                                                       [{'file_path': 'app/services/example.py'}], top_k=4)
    assert len(sources) <= 4
    assert all('python' in row['languages'] or 'any' in row['languages'] for row in sources)
