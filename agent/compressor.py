from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Any

from agent.diff import file_header, hunk_fragment, parse_diff, single_file, split_diff

MAX_CONTEXT_TOKENS = 4000


def generated_path(path):
    name = PurePosixPath(path).name.casefold()
    return name in {'package-lock.json', 'yarn.lock', 'uv.lock', 'poetry.lock'} or name.endswith(('.min.js', '.min.css'))


def classify_diff_change(diff: str) -> str:
    """Describe the textual change; never decide semantic safety from whitespace."""
    if any(line.startswith(('old mode ', 'new mode ', 'rename from ', 'rename to ', 'copy from ', 'copy to '))
           for line in diff.splitlines()):
        return 'content'
    try:
        patches = parse_diff(diff)
    except ValueError:
        return 'content'
    changed = [line.value for file in patches for hunk in file for line in hunk if line.is_added or line.is_removed]
    if changed and all(not value.strip() for value in changed):
        return 'blank_lines_only'
    for file in patches:
        for hunk in file:
            old = [line.value for line in hunk if line.is_removed or line.is_context]
            new = [line.value for line in hunk if line.is_added or line.is_context]
            if old != new:
                return 'content'
    if changed and any(line.line_type == '\\' for file in patches for hunk in file for line in hunk):
        return 'eof_newline_only'
    return 'content'


def estimate_tokens(text: str) -> int:
    # Yếu tố 4: Ước lượng token an toàn, không cần tokenizer nặng
    return max(1, round(len(text) / 3.5)) if text else 0

def compress_diff(raw_diff: str, max_context_lines: int = 2) -> str:
    if not raw_diff or not raw_diff.strip():
        return ''
    blocks = []
    for block in split_diff(raw_diff):
        metadata = single_file(block, metadata_only=True)
        if generated_path(metadata.path) or PurePosixPath(metadata.path).suffix.casefold() == '.svg':
            continue
        fragments = []
        for hunk in single_file(block):
            changed = [i for i, line in enumerate(hunk) if line.is_added or line.is_removed]
            keep = {i for position in changed
                    for i in range(max(0, position - max_context_lines), min(len(hunk), position + max_context_lines + 1))}
            keep.update(i for i, line in enumerate(hunk) if line.line_type == '\\' and i - 1 in keep)
            runs = []
            for i in sorted(keep):
                if runs and i == runs[-1][-1] + 1:
                    runs[-1].append(i)
                else:
                    runs.append([i])
            fragments.extend(hunk_fragment(hunk, run[0], run[-1] + 1) for run in runs)
        if fragments:
            blocks.append(file_header(block) + ''.join(fragments))
    return '\n'.join(blocks)


def compress_prompt_context(context: str, max_context_lines: int = 2) -> str:
    """Compress git hunks without deleting non-diff inputs or retrieved evidence.

    ReAct can receive raw code, a git patch, or a patch followed by a
    retrieved-standards section. Only real patch hunks should be pruned.
    """
    if not context.lstrip().startswith("diff --git "):
        return context

    evidence_heading = "\n\n### Retrieved standards "
    patch, separator, evidence = context.partition(evidence_heading)
    compact = compress_diff(patch, max_context_lines=max_context_lines)
    if not compact and "@@" not in patch:
        # A rename or binary patch may have no text hunks.
        compact = patch[:16_000]
    return compact + (separator + evidence if separator else "")


def compress_trajectory(steps: Sequence[Any], max_tokens: int = MAX_CONTEXT_TOKENS, keep_recent: int = 3) -> str:
    """Nén trajectory tĩnh bằng Python thuần (Yếu tố 7), an toàn với format ReAct text (Yếu tố 1, 3)."""
    def render(step, cap):
        observation = getattr(step, 'observation', None)
        if isinstance(observation, str) and len(observation) > cap:
            update = {'observation': observation[:cap] + '\n[...Observation truncated to save context window...]'}
            return step.model_copy(update=update).to_readable_string()
        return step.to_readable_string()

    texts = [render(step, 1500 if i >= len(steps) - keep_recent else 300) for i, step in enumerate(steps)]
    if not texts:
        return ''

    n = len(texts)
    for first in range(n):
        out = [f"[{first} earlier steps omitted]"] if first else []
        out += [
            t
            for i, t in enumerate(texts) if i >= first
        ]
        result = "\n\n".join(out)

        # Yếu tố 8: Dừng cắt nếu thỏa mãn ngân sách token
        if estimate_tokens(result) <= max_tokens:
            return result

    # Even the most recent observation may exceed the entire budget. Never
    # return an over-budget value just because there are no older steps left.
    char_budget = max(0, int(max_tokens * 3.5))
    marker = "\n[...Observation truncated to save context window...]"
    if char_budget <= len(marker):
        return marker.strip()[:char_budget]
    return result[:char_budget - len(marker)] + marker
