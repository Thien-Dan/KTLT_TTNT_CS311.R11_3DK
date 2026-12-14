"""Offline catalog validation and retrieval inspection: python -m rag --help."""

import argparse
import json
from pathlib import Path

from rag.catalog import DEFAULT_CATALOG
from rag.retriever import KnowledgeRetrieverTool


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["validate", "search"])
    parser.add_argument("query", nargs="?", default="")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--code-file", type=Path)
    parser.add_argument("--file-path", help="Repository-relative path used for metadata filtering")
    parser.add_argument("--top-k", type=int, default=8)
    args = parser.parse_args()
    engine = KnowledgeRetrieverTool(args.catalog)
    if args.action == "validate":
        result = {"chunks": len(engine.rules),
                  "rules": sum(row['content_kind'] != 'project_context' for row in engine.rules),
                  "project_rules": sum(row['content_kind'] == 'project_rule' for row in engine.rules),
                  "context_chunks": sum(row['content_kind'] == 'project_context' for row in engine.rules),
                  "fingerprint": engine.catalog.fingerprint}
    elif args.code_file:
        files = [{'file_path': args.file_path}] if args.file_path else []
        result = engine.retrieve_for_diff(args.code_file.read_text(encoding="utf-8"), files, args.top_k)
    else:
        result = engine.search(args.query, top_k=args.top_k, file_paths=[args.file_path] if args.file_path else None)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
