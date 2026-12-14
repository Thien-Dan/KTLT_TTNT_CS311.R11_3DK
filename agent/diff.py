"""Shared unified-diff parsing; coordinates always come from python-unidiff."""

from unidiff import PatchSet
from unidiff.errors import UnidiffParseError
from unidiff.patch import Hunk


def split_diff(text):
    blocks, current = [], []
    for line in text.splitlines(keepends=True):
        if line.startswith('diff --git ') and current:
            blocks.append(''.join(current))
            current = []
        current.append(line)
    if current:
        blocks.append(''.join(current))
    return [block for block in blocks if block.strip()]


def file_header(text):
    return text.partition('\n@@ ')[0].rstrip('\n') + '\n'


def parse_diff(text):
    try:
        return PatchSet(text if text.endswith('\n') else text + '\n')
    except (UnidiffParseError, ValueError, IndexError) as exc:
        raise ValueError('Bản vá không hợp lệ; số dòng hoặc cấu trúc hunk không khớp.') from exc


def single_file(text, *, metadata_only=False):
    patch = parse_diff(file_header(text) if metadata_only else text)
    if len(patch) != 1:
        raise ValueError('Cần đúng một tệp trong bản vá git.')
    return patch[0]


def hunk_fragment(original, start, end):
    lines = original[start:end]
    old = [line.source_line_no for line in lines if line.source_line_no is not None]
    new = [line.target_line_no for line in lines if line.target_line_no is not None]
    old_cursor = original.source_start + (original.source_length == 0) + sum(
        line.source_line_no is not None for line in original[:start])
    new_cursor = original.target_start + (original.target_length == 0) + sum(
        line.target_line_no is not None for line in original[:start])
    hunk = Hunk(old[0] if old else max(0, old_cursor - 1), len(old),
                new[0] if new else max(0, new_cursor - 1), len(new), original.section_header)
    hunk.extend(lines)
    return str(hunk)
