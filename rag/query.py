"""Build retrieval text from code and Python syntax, without pattern-to-rule mappings."""

import ast
import textwrap
from dataclasses import dataclass

from agent.diff import parse_diff

STOP_WORDS = {
    "a", "an", "the", "is", "are", "to", "of", "in", "on", "for", "and", "or", "with",
    "from", "as", "by", "can", "should", "be", "not", "use", "code", "def", "return",
    "import", "class", "self", "none", "true", "false", "int", "str", "diff", "git",
    "example", "py", "old", "new", "file", "line", "data", "value", "function",
}



def words(text):
    word = ''
    for char in text:
        if char.isalnum() or char == '_':
            if word and word[-1].islower() and char.isupper():
                yield word
                word = ''
            word += char
        elif word:
            yield word
            word = ''
    if word:
        yield word


def tokens(text):
    return [part.casefold() for word in words(text) for part in word.split('_')
            if len(part) > 1 and part.casefold() not in STOP_WORDS]


@dataclass(frozen=True)
class CodeQuery:
    text: str
    rule_ids: tuple[str, ...] = ()
    structure: str = ''


def changed_code(context):
    if not context.lstrip().startswith('diff --git '):
        return context
    return '\n'.join(line[1:] for line in context.splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


def build_code_query(context):
    code = changed_code(context)
    syntax = code
    if context.lstrip().startswith('diff --git '):
        try:
            syntax = ''.join(line.value for file in parse_diff(context) for hunk in file
                             for line in hunk if line.is_added or line.is_context)
        except ValueError:
            pass
    try:
        tree = ast.parse(textwrap.dedent(syntax))
    except (SyntaxError, ValueError, RecursionError):
        return CodeQuery(code[:8000])
    hints = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                isinstance(value, (ast.List, ast.Dict, ast.Set)) for value in node.args.defaults):
            hints.append('mutable default argument shared list dictionary set')
        elif isinstance(node, ast.ExceptHandler) and node.type is None:
            hints.append('bare except exception handling')
    # The syntax dump is evidence for inspection, not lexical ranking noise or a verdict.
    return CodeQuery('\n'.join(dict.fromkeys(hints)), structure=ast.dump(tree, include_attributes=False)[:8000])
