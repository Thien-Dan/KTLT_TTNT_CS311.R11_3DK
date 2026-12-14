"""Static source declarations/calls with explicit limits; never inferred runtime routing."""

import ast
import io
import tokenize


def inspect_patch(path, lines, complete_source=None):
    complete = complete_source is not None or any(line in ("new file mode 100644", "--- /dev/null") for line in lines)
    code = "\n".join(line[1:] for line in lines if line.startswith(("+", " ")) and not line.startswith("+++"))
    if complete_source is not None:
        code = complete_source
    declarations, calls = [], []
    if path.endswith(".py") and complete:
        try:
            tree = ast.parse(code)
        except SyntaxError:
            tree = None
        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    declarations.append({"name": node.name, "kind": type(node).__name__, "line": node.lineno})
                elif isinstance(node, ast.Call):
                    calls.append({"expression": ast.unparse(node.func)[:150], "line": node.lineno})
            return {"file_path": path, "parser": "python_ast", "source_complete": True,
                    "declarations": declarations[:60], "static_calls": calls[:60],
                    "truncated": len(declarations) > 60 or len(calls) > 60,
                    "limitation": "Lời gọi tĩnh, chưa giải quyết dynamic dispatch, caller ngoài snapshot hoặc đường thực thi."}
    for number, line in enumerate(lines, 1):
        code = line[1:] if line.startswith(("+", " ")) else ""
        if not path.endswith('.py'):
            continue
        try:
            stream = tokenize.generate_tokens(io.StringIO(code.lstrip()).readline)
            first = next(stream)
            if first.type == tokenize.NAME and first.string in {'from', 'import', 'def', 'class', 'async'}:
                declarations.append({'patch_line': number, 'declaration': code[:150]})
        except (StopIteration, tokenize.TokenError, IndentationError):
            continue
    return {"file_path": path, "parser": "patch_declarations", "source_complete": False,
            "declarations": declarations[:30], "static_calls": [],
            "limitation": "Bản vá không phải toàn tệp; cần read_source ở commit ghim để phân tích quan hệ đầy đủ."}
