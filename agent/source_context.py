"""Read-only, revision-bound source access shared by review and conversation."""

import ast
import asyncio
import hashlib
import inspect
import json
import re
import threading
from collections import OrderedDict
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent.redaction import redact
from agent.review_policy import SOURCE_EXTENSIONS
from tools.review_tools import _private_patch


class SourceSearchArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')

    query: str = Field(min_length=1, max_length=120)
    file_paths: list[Annotated[str, Field(min_length=1, max_length=2048)]] = Field(min_length=1, max_length=3)


class SourceListArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')

    prefix: str = Field(default='', max_length=2048)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=30, ge=1, le=40)


class SourceTreeSearchArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')

    query: str = Field(min_length=1, max_length=120)
    prefix: str = Field(default='', max_length=2048)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=20)
    pages: int = Field(default=1, ge=1, le=6)
    goal: Literal['example', 'absence', 'all'] = 'all'


class SnapshotSource:
    def __init__(self, index, snapshot_hash, *, target=None, client=None, progress_cache=None, thread_id=None):
        self.index, self.snapshot_hash = index, snapshot_hash
        self.target, self.client = target or {}, client
        if thread_id and hasattr(client, 'for_review'):
            self.client = client.for_review(thread_id)
        self.cache = OrderedDict()
        self._source_lock = threading.Lock()
        self.tree = None
        self._search_lock = threading.Lock()
        self._progress = {}
        self._complete_queries = OrderedDict()
        self._progress_cache = progress_cache
        if progress_cache is not None:
            scope = json.dumps(['search-v1', thread_id, snapshot_hash, self.target], sort_keys=True)
            self._progress_key = hashlib.sha256(scope.encode()).hexdigest()
            progress_cache.register(self._progress_key, thread_id)

    def _load_lines(self, file_path, sha):
        # Only share cache entries within this immutable snapshot and client.
        with self._source_lock:
            if file_path not in self.cache:
                content = self.client.get_file_content(self.target["owner"], self.target["repo"], file_path, sha)
                if inspect.isawaitable(content):
                    content = asyncio.run(content)
                if not isinstance(content, str) or len(content) > 512000:
                    raise ValueError("Tệp nguồn không phải văn bản hoặc vượt giới hạn đọc.")
                self.cache[file_path] = content.splitlines()
                if len(self.cache) > 16:
                    self.cache.popitem(last=False)
            self.cache.move_to_end(file_path)
            return self.cache[file_path]

    def list_files(self, prefix='', offset=0, limit=30, *, rank_source=False):
        if offset < 0 or not 1 <= limit <= 40 or '..' in PurePosixPath(prefix).parts or prefix.startswith('/'):
            raise ValueError('Phạm vi hoặc phân trang tệp nguồn không hợp lệ.')
        sha = self.target.get('head_sha', '')
        pinned = bool(self.client and re.fullmatch(r'[a-fA-F0-9]{40,64}', sha) and hasattr(self.client, 'get_tree'))
        if pinned:
            with self._source_lock:
                if self.tree is None:
                    tree = self.client.get_tree(self.target['owner'], self.target['repo'], sha)
                    if inspect.isawaitable(tree):
                        tree = asyncio.run(tree)
                    rows = tree.get('tree', [])
                    self.tree = {'paths': [r['path'] for r in rows[:5000] if r.get('type') == 'blob' and not _private_patch(r['path'])],
                                 'truncated': bool(tree.get('truncated')) or len(rows) > 5000}
                paths = self.tree['paths']
                truncated = self.tree['truncated']
        else:
            paths, truncated = list(self.index.blocks), True
        paths = sorted(path for path in paths if path.startswith(prefix))
        if rank_source:
            # One stable order across reviewers, independent of the active unit.
            changed_dirs = {PurePosixPath(path).parent for path in self.index.blocks}

            def priority(path):
                p = PurePosixPath(path)
                return (p.suffix.lower() not in SOURCE_EXTENSIONS, path not in self.index.blocks,
                        p.parent not in changed_dirs)

            paths.sort(key=priority)
        selected = []
        for path in paths[offset:offset+limit]:
            if selected and len(json.dumps([*selected, path], ensure_ascii=False)) > 5000:
                break
            selected.append(path)
        return {'files': selected, 'next_offset': offset+len(selected) if offset+len(selected) < len(paths) else None,
                'revision': sha if pinned else None, 'truncated': truncated,
                'scope': 'Cây tệp ở commit đã chọn; cần đọc nội dung để kết luận.' if pinned else 'Chỉ có tệp trong bản vá, chưa có cây toàn repository.'}

    def find(self, query, file_paths):
        if not 1 <= len(file_paths) <= 3 or not 1 <= len(query) <= 120:
            raise ValueError('Chỉ tìm chuỗi dài 1–120 ký tự trong 1–3 tệp được chỉ định.')
        pages, scanned = [], []
        def bounded(payload):
            while payload['pages'] and len(json.dumps(payload, ensure_ascii=False)) > 6500:
                payload['pages'].pop()
                payload['truncated'] = True
            if len(json.dumps(payload, ensure_ascii=False)) > 6500:
                raise ValueError('Thông tin đường dẫn quá dài; hãy tìm trong một tệp cụ thể.')
            return payload
        for path in dict.fromkeys(file_paths):
            scanned.append(path)
            first = self.read(path)
            if first['kind'] == 'diff':
                for line, text in enumerate(self.index.blocks[path], 1):
                    if query.casefold() in text.casefold():
                        pages.append({**self.index.read(path, max(1, line-2), 5), 'kind':'diff'})
                        if len(pages) >= 8:
                            return bounded({'pages':pages,'truncated':True,'searched_files':scanned,'scope':'Chỉ phần bản vá được cung cấp.'})
                continue
            for line, text in enumerate(self._load_lines(path, first['revision']), 1):
                if query.casefold() in text.casefold():
                    pages.append(self.read(path, max(1, line-2), 5))
                    if len(pages) >= 8:
                        return bounded({'pages': pages, 'truncated': True, 'searched_files': scanned, 'scope': 'Chỉ các tệp được chỉ định, không phải mọi caller trong repo.'})
        return bounded({'pages': pages, 'truncated': False, 'searched_files': scanned,
                'scope': 'Tìm chuỗi tĩnh, không xác minh dynamic dispatch hoặc đường thực thi.'})

    def search_tree(self, query, prefix='', offset=0, limit=3):
        """Search one bounded page of pinned paths; callers must inspect pagination and scope."""
        if not 1 <= len(query) <= 120 or not 1 <= limit <= 20:
            raise ValueError('Chuỗi tìm kiếm cần dài 1–120 ký tự.')
        listing = self.list_files(prefix, offset, limit=limit, rank_source=True)
        if listing['revision'] is None:
            raise ValueError('Tìm ngoài diff cần cây nguồn ghim theo commit; bản vá hiện tại chưa đủ.')
        pages, scanned, seen, truncated = [], [], set(), False
        for path in listing['files']:
            if len(pages) >= 8:
                break
            result = self.find(query, [path])
            scanned.extend(result['searched_files'])
            for page in result['pages']:
                matches = [row for row in page.get('lines', []) if query.casefold() in row['text'].casefold()]
                fragments = [self.read(path, row['line'], 1) for row in matches] or [page]
                for fragment in fragments:
                    identity = fragment['citation_id']
                    if identity not in seen and len(pages) < 8:
                        pages.append(fragment)
                        seen.add(identity)
                        truncated = truncated or fragment.get('truncated', False)
                    elif identity not in seen:
                        truncated = True
            if result['truncated']:
                truncated = True
                break
        following = offset + len(scanned) if len(scanned) < len(listing['files']) else listing['next_offset']
        payload = {'pages': pages, 'searched_files': scanned, 'truncated': truncated or len(scanned) < len(listing['files']),
                'matches_omitted': truncated,
                'revision': listing['revision'], 'next_offset': following,
                'tree_truncated': listing['truncated'],
                'scope': 'Chỉ tìm chuỗi trong trang tệp đã quét tại commit ghim. Đọc thêm ngữ cảnh bằng read_source; truncated không chứng minh đã tìm mọi caller.'}
        while pages and len(json.dumps(payload, ensure_ascii=False)) > 6500:
            pages.pop()
            payload['truncated'] = True
            payload['matches_omitted'] = True
        return payload

    def review_search(self, query, prefix='', offset=0, limit=3, goal='all'):
        """Continue a contiguous search even if another reviewer restarts at zero."""
        if (offset < 0 or not 1 <= limit <= 20 or not 1 <= len(query) <= 120
                or '..' in PurePosixPath(prefix).parts or prefix.startswith('/')):
            raise ValueError('Phân trang không hợp lệ.')
        slot = hashlib.sha256(json.dumps([query.casefold(), prefix]).encode()).hexdigest()
        with self._search_lock:
            cache = self._progress_cache
            previous = (cache.get(self._progress_key, slot) if cache else self._progress.get(slot)) or {}
            start = previous.get('next_offset', 0)
            if start is None:
                return dict(previous, searched_files=[], replayed=True)
            if goal == 'example' and previous.get('pages') and offset == 0:
                return dict(previous, searched_files=[], replayed=True)
            if not previous:
                for (literal, scope), complete in reversed(self._complete_queries.items()):
                    if literal in query.casefold() and prefix.startswith(scope):
                        hits = [p for p in complete['pages'] if p['file_path'].startswith(prefix)
                                and any(query.casefold() in row['text'].casefold() for row in p['lines'])]
                        return dict(complete, pages=hits, searched_files=[], offset=0, replayed=True)
            # A requested offset cannot skip unvisited paths or rewind a shared search.
            page = self.search_tree(query, prefix, start, limit)
            page['offset'] = start
            page['scope'] = 'Pinned literal search. Read hits in context. Only search_complete=true exhausts this query and prefix.'
            page['matches_omitted'] |= previous.get('matches_omitted', False)
            page['pages'].extend(previous.get('pages', []))
            page['search_complete'] = False
            while len(page['pages']) > 8 or len(json.dumps(page, ensure_ascii=False)) > 5200:
                if not page['pages']:
                    raise ValueError('Đường dẫn quá dài, giảm limit để tiếp tục.')
                page['pages'].pop()
                page['matches_omitted'] = True
            page['truncated'] |= page['matches_omitted']
            page['search_complete'] = page['next_offset'] is None and not page['tree_truncated'] and not page['matches_omitted']
            saved = json.loads(redact(json.dumps(dict(page, searched_files=[]), ensure_ascii=False)))
            saved['redacted_hits'] = previous.get('redacted_hits', False) or saved['pages'] != page['pages']
            if (page['search_complete'] and not saved['redacted_hits']
                    and all(len(p.get('lines', [])) == 1 and not p.get('truncated') for p in page['pages'])):
                self._complete_queries[query.casefold(), prefix] = saved
                if len(self._complete_queries) > 32:
                    self._complete_queries.popitem(last=False)
            if cache:
                cache.save(self._progress_key, slot, saved)
            else:
                self._progress[slot] = saved
            return page

    def lookup_definition(self, file_path, symbol):
        """Follow up to three explicit from-imports without executing the target."""
        name, dot, member = symbol.partition('.')
        if not file_path.endswith('.py') or not name.isidentifier() or (dot and not member.isidentifier()):
            raise ValueError('Cần tên Python và tệp .py.')
        path = file_path
        seen = set()
        for depth in range(4):
            if (path, name) in seen:
                break
            seen.add((path, name))
            if self.read(path)['kind'] != 'source':
                raise ValueError('Cần nguồn ghim để tìm định nghĩa.')
            try:
                body = ast.parse('\n'.join(self._load_lines(path, self.target['head_sha']))).body
            except (SyntaxError, RecursionError) as exc:
                raise ValueError('Không thể phân tích tĩnh tệp này.') from exc
            definitions = [node for node in body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                           and node.name == name]
            imports = [(node, alias) for node in body if isinstance(node, ast.ImportFrom) and node.module
                       for alias in node.names if (alias.asname or alias.name) == name]
            if len(imports) + len(definitions) != 1:
                break
            if definitions:
                node = definitions[0]
                if member:
                    if not isinstance(node, ast.ClassDef):
                        break
                    members = []
                    for entry in node.body:
                        if isinstance(entry, (ast.FunctionDef, ast.AsyncFunctionDef)) and entry.name == member:
                            members.append(entry)
                        elif isinstance(entry, (ast.Assign, ast.AnnAssign)):
                            targets = entry.targets if isinstance(entry, ast.Assign) else [entry.target]
                            if any(isinstance(t, ast.Name) and t.id == member for t in targets):
                                members.append(entry)
                    if len(members) != 1:
                        break
                    node = members[0]
                decorators = getattr(node, 'decorator_list', [])
                start = decorators[0].lineno if decorators else node.lineno
                page = self.read(path, start, min(100, node.end_lineno - start + 1))
                page['definition_complete'] = not page['truncated'] and page['end_line'] == node.end_lineno
                page['definition_symbol'] = symbol
                page['definition_end'] = node.end_lineno
                return page
            if depth == 3:
                break
            node, alias = imports[0]
            parents = PurePosixPath(path).parents
            if node.level > len(parents):
                break
            base = parents[node.level - 1] if node.level else PurePosixPath()
            module = base.joinpath(*node.module.split('.'))
            paths = self.list_files(str(module), limit=40)['files']
            candidates = [p for p in (str(module) + '.py', str(module / '__init__.py')) if p in paths]
            if len(candidates) != 1:
                break
            path, name = candidates[0], alias.name
        raise ValueError('Chưa định vị được định nghĩa duy nhất. Đọc import hoặc tìm trong cây nguồn ghim.')

    def read(self, file_path, start_line=1, line_count=60):
        path = PurePosixPath(file_path)
        if (len(file_path) > 2048 or path.is_absolute() or ".." in path.parts or "\\" in file_path or ":" in file_path
                or _private_patch(file_path) or str(path) != file_path):
            raise ValueError("Không được đọc đường dẫn riêng tư hoặc nằm ngoài kho mã.")
        if not 1 <= start_line or not 1 <= line_count <= 100:
            raise ValueError("Chỉ đọc tối đa 100 dòng, bắt đầu từ dòng 1.")
        sha = self.target.get("head_sha", "")
        if not self.client or not re.fullmatch(r"[a-fA-F0-9]{40,64}", sha):
            if file_path not in self.index.blocks:
                raise ValueError("Chưa có nguồn ghim theo commit cho tệp này. Hãy đính kèm mã liên quan.")
            page = self.index.read(file_path, start_line, line_count)
            return {**page, "kind": "diff", "partial_source": True,
                    "limitation": "Đây là dòng bản vá, không phải toàn bộ tệp ở commit."}
        lines = self._load_lines(file_path, sha)
        if start_line > max(1, len(lines)):
            raise ValueError("Dòng bắt đầu nằm ngoài tệp nguồn.")
        end = min(len(lines), start_line + line_count - 1)
        page_lines = []
        for number in range(start_line, end + 1):
            row = {'line': number, 'text': lines[number-1][:1500]}
            if page_lines and len(json.dumps([*page_lines, row], ensure_ascii=False)) > 5000:
                break
            page_lines.append(row)
        end = start_line + len(page_lines) - 1
        identity = hashlib.sha256((sha + ":" + file_path).encode()).hexdigest()[:16]
        return {"citation_id": f"source:v1:{identity}:{start_line}-{end}", "kind": "source",
                "file_path": file_path, "revision": sha, "snapshot_sha256": self.snapshot_hash,
                "start_line": start_line, "end_line": end,
                "lines": page_lines,
                "truncated": any(len(line) > 1500 for line in lines[start_line - 1:end]),
                "next_line": end + 1 if end < len(lines) else None}

    def complete_text(self, file_path):
        """Return a complete pinned file or a complete new-file patch, for static verification."""
        page = self.read(file_path)
        if page['kind'] == 'source':
            return '\n'.join(self._load_lines(file_path, page['revision'])) + '\n'
        lines = self.index.blocks.get(file_path, [])
        if not any(line in ('new file mode 100644', '--- /dev/null') for line in lines):
            return None
        from agent.finding_evidence import source_lines
        locations = source_lines('\n'.join(lines))
        if any(side == 'OLD' for side, _ in locations):
            return None
        new = {number: text for (side, number), text in locations.items() if side == 'NEW'}
        if sorted(new) != list(range(1, len(new)+1)):
            return None
        return '\n'.join(new[number] for number in sorted(new)) + '\n'

    def search(self, query, max_results=15):
        if not query or len(query) > 120 or not 1 <= max_results <= 30:
            raise ValueError("Từ khóa hoặc giới hạn tìm kiếm không hợp lệ.")
        hits = []
        for path, lines in self.index.blocks.items():
            for number, line in enumerate(lines, 1):
                if query.casefold() in line.casefold():
                    hits.append({"file_path": path, "patch_line": number, "code": line[:250]})
        return {"success": True, "matches": hits[:max_results], "truncated": len(hits) > max_results,
                "scope": "Chỉ tìm trong các tệp thay đổi của snapshot; không phải toàn repository."}
