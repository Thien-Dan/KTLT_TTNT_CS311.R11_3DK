"""Symbolic (0-token) AST & structural diff signal extractor for Neuro-Symbolic Code Review.

Extracts general-purpose, language-grounded hypotheses directly from unified diffs:
1. Near-miss identifier/attribute typos between removed/context lines and added lines.
2. Defensive guard removals (hasattr/isinstance/None-checks/try-except).
3. Python API symmetry & interface hints (missing reflexive dunders, getter-method candidates).
4. Cross-file surface summary (code vs. tests vs. docs vs. templates).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from agent.diff import parse_diff

_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{5,}\b")
_ATTR_RE = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]{4,})\b")
_DUNDER_PAIRS = {
    "__matmul__": "__rmatmul__",
    "__add__": "__radd__",
    "__sub__": "__rsub__",
    "__mul__": "__rmul__",
    "__truediv__": "__rtruediv__",
    "__enter__": "__exit__",
    "__aenter__": "__aexit__",
}
_GUARD_PATTERNS = [
    (re.compile(r"\bhasattr\s*\("), "Removed `hasattr(...)` compatibility/attribute guard"),
    (re.compile(r"\bisinstance\s*\("), "Removed `isinstance(...)` type guard"),
    (re.compile(r"\bis\s+not\s+None\b|\bis\s+None\b"), "Changed or removed `None` guard"),
    (re.compile(r"\bexcept\s+[A-Za-z_]"), "Removed exception handler"),
]


@dataclass(frozen=True)
class DiffSignal:
    kind: str
    file_path: str
    line_number: int | None
    summary: str
    evidence: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > 2:
        return 3
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def extract_diff_signals(diff_text: str, *, max_signals: int = 12) -> dict[str, Any]:
    """Analyze a unified diff and return structured symbolic hypotheses + PR surface summary."""
    signals: list[DiffSignal] = []
    surface = {"code": [], "tests": [], "docs": [], "other": []}

    try:
        patched_files = list(parse_diff(diff_text))
    except Exception:
        return {"surface": surface, "signals": []}

    for pf in patched_files:
        path = pf.path
        low = path.replace("\\", "/").lower()
        if low.endswith((".rst", ".md", ".txt", ".adoc")):
            surface["docs"].append(path)
        elif "/tests/" in f"/{low}" or low.startswith("tests/") or low.rsplit("/", 1)[-1].startswith("test_") or low.endswith("_test.py"):
            surface["tests"].append(path)
        elif low.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".java", ".rs", ".c", ".cpp")):
            surface["code"].append(path)
        else:
            surface["other"].append(path)

        if not low.endswith(".py"):
            continue

        for hunk in pf:
            added = [(ln.target_line_no, ln.value.rstrip("\n")) for ln in hunk if ln.is_added]
            removed = [(ln.source_line_no, ln.value.rstrip("\n")) for ln in hunk if ln.is_removed]
            context = [ln.value.rstrip("\n") for ln in hunk if ln.is_context]

            added_text = "\n".join(text for _, text in added)
            removed_text = "\n".join(text for _, text in removed)
            baseline_text = removed_text + "\n" + "\n".join(context)

            # 1. Near-miss attribute/identifier typo between added lines and removed/context lines
            base_attrs = set(_ATTR_RE.findall(baseline_text))
            seen_typos: set[tuple[str, str]] = set()
            for lineno, line in added:
                for attr in _ATTR_RE.findall(line):
                    if attr in base_attrs:
                        continue
                    for ref in base_attrs:
                        if attr.lower() == ref.lower():
                            continue
                        if _edit_distance(attr, ref) <= 2 and (attr, ref) not in seen_typos:
                            seen_typos.add((attr, ref))
                            signals.append(DiffSignal(
                                kind="near_miss_attribute",
                                file_path=path,
                                line_number=lineno,
                                summary=f"Added attribute `.{attr}` is edit-distance <= 2 from existing/removed `.{ref}` (possible typo).",
                                evidence=line.strip()[:160],
                            ))

            # 2. Defensive guard removal
            for pat, desc in _GUARD_PATTERNS:
                if pat.search(removed_text) and not pat.search(added_text):
                    first_removed = next((t for _, t in removed if pat.search(t)), "")
                    first_added_line = added[0][0] if added else (removed[0][0] if removed else None)
                    signals.append(DiffSignal(
                        kind="guard_removal",
                        file_path=path,
                        line_number=first_added_line,
                        summary=f"{desc}; verify whether removing this guard breaks compatibility or edge cases.",
                        evidence=first_removed.strip()[:160],
                    ))

            # 3. Suspicious comparison with explicit str(...) on added lines
            for lineno, line in added:
                if re.search(r"[<>]=?\s*str\s*\(", line):
                    signals.append(DiffSignal(
                        kind="suspicious_type_comparison",
                        file_path=path,
                        line_number=lineno,
                        summary="Comparing an object against `str(...)` with ordering operator (< / >); verify Python 3 type compatibility.",
                        evidence=line.strip()[:160],
                    ))

            # 4. API symmetry (dunder pairs) & simple getter method candidates
            for lineno, line in added:
                m_dunder = re.search(r"^\s*def\s+(__[a-z]+__)\s*\(", line)
                if m_dunder:
                    dunder = m_dunder.group(1)
                    partner = _DUNDER_PAIRS.get(dunder)
                    if partner and partner not in added_text and partner not in baseline_text:
                        signals.append(DiffSignal(
                            kind="api_symmetry",
                            file_path=path,
                            line_number=lineno,
                            summary=f"Added `{dunder}` without companion `{partner}`; verify whether reflexive/paired method is needed.",
                            evidence=line.strip()[:160],
                        ))

            for idx, (lineno, line) in enumerate(added):
                m_meth = re.search(r"^\s*def\s+([a-z_][a-z0-9_]*)\s*\(\s*self\s*\)\s*:", line)
                if m_meth and not m_meth.group(1).startswith("_"):
                    prev_line = added[idx - 1][1] if idx > 0 else ""
                    if "@property" not in prev_line:
                        body_window = "\n".join(t for _, t in added[idx + 1 : idx + 5])
                        if re.search(r"return\s+self\.[a-zA-Z0-9_]+", body_window):
                            signals.append(DiffSignal(
                                kind="interface_property_candidate",
                                file_path=path,
                                line_number=lineno,
                                summary=f"Zero-arg method `{m_meth.group(1)}(self)` returns an internal attribute; check if `@property` is more appropriate for the API.",
                                evidence=line.strip()[:160],
                            ))

    # Deduplicate signals
    unique: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, int | None, str]] = set()
    for sig in signals:
        key = (sig.kind, sig.file_path, sig.line_number, sig.summary)
        if key not in seen_keys:
            seen_keys.add(key)
            unique.append(sig.to_dict())
        if len(unique) >= max_signals:
            break

    return {"surface": surface, "signals": unique}
