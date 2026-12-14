"""Decode structured model output; Markdown is parsed only for legacy envelopes."""

import json

from markdown_it import MarkdownIt

MARKDOWN = MarkdownIt('commonmark')


def code_blocks(text):
    blocks = [token for token in MARKDOWN.parse(text) if token.type == 'fence']
    lines = text.splitlines()
    for block in blocks:
        closing = lines[block.map[1] - 1].strip()
        if len(closing) < len(block.markup) or set(closing) != {block.markup[0]}:
            raise ValueError('Khối mã thiếu dấu đóng.')
    return blocks


def load_json(text):
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        blocks = [block for block in code_blocks(text) if block.info.strip().casefold() in ('', 'json')]
        if len(blocks) != 1:
            raise ValueError('Cần đúng một đối tượng JSON, không thêm lời dẫn.') from None
        return json.loads(blocks[0].content)
