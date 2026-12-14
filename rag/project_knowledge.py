"""Ingest the team's deployment-owned Markdown, never documents from a reviewed PR."""

import hashlib
from pathlib import Path

import yaml

DEFAULT_KNOWLEDGE = Path(__file__).resolve().parent.parent / 'knowledge'
PROJECT_SOURCE = 'https://github.com/se373agenticengineering/nhom-52/blob/main/knowledge/'


def load_project_knowledge(directory: str | Path) -> list[dict]:
    directory = Path(directory)
    chunks = []

    def chunk(source, text, rule_id, title, excerpt, **metadata):
        return dict(rule_id=rule_id, category='project_context', severity='info', title=title,
                    standard='Tài liệu nhóm 52', url=PROJECT_SOURCE + source,
                    excerpt=excerpt, source_version=hashlib.sha256(text.encode()).hexdigest(),
                    content_kind='project_context', **metadata)

    source = 'CONVENTIONS.md'
    text = (directory / source).read_text(encoding='utf-8')
    for section in text.split('\n## ')[1:]:
        heading, _, body = section.partition('\n')
        rule_id, separator, title = heading.partition(':')
        _, fence, rest = body.partition('```yaml\n')
        metadata_text, closing, excerpt = rest.partition('```')
        if not separator or not fence or not closing:
            raise ValueError('Mỗi quy ước cần mã, tiêu đề và metadata YAML.')
        metadata = yaml.safe_load(metadata_text)
        if not isinstance(metadata, dict) or set(metadata) != {'group', 'languages', 'paths'}:
            raise ValueError('Metadata quy ước cần đúng group, languages và paths.')
        if not metadata['group'] or not metadata['languages'] or not metadata['paths']:
            raise ValueError('Phạm vi và nhóm quy ước không được rỗng.')
        rule = chunk(source, text, rule_id.strip(), title.strip(), excerpt.strip(), **metadata)
        rule.update(category='style', standard='Quy ước nhóm 52', content_kind='project_rule',
                    keywords=metadata['group'] + ' ' + title.strip())
        rule['url'] += '#L' + str(text[:text.index('\n## ' + heading)].count('\n') + 2)
        chunks.append(rule)
    if not chunks:
        raise ValueError('Kho quy ước phải có ít nhất một quy tắc.')

    source = 'REVIEW_CHECKLIST.md'
    text = (directory / source).read_text(encoding='utf-8')
    group = ''
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith('## '):
            group = line.removeprefix('## ').strip()
        elif line.startswith('- **'):
            rule_id, separator, question = line.removeprefix('- **').partition(':**')
            if not separator:
                raise ValueError('Mục checklist cần mã và nội dung.')
            item = chunk(source, text, rule_id, question.strip(), question.strip(), group=group)
            item['url'] += '#L' + str(number)
            chunks.append(item)

    for path in [directory / 'architecture.md', *sorted((directory / 'adr').glob('*.md'))]:
        text = path.read_text(encoding='utf-8')
        source = path.relative_to(directory).as_posix()
        chunks.append(chunk(source, text, 'CTX:' + source, text.splitlines()[0].lstrip('# '), text.strip()))
    return chunks
