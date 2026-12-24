"""Task B: read-only code-review tools for Team 52."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent.diff import parse_diff

BLOCKED = {".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", "logs", ".pytest_cache"}
EXTS = {".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".c", ".cpp", ".h", ".hpp", ".go", ".rs", ".sql", ".json", ".yml", ".yaml", ".toml", ".md", ".txt", ".html", ".css"}
MAX_DIFF = 200000

class GitDiffArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["provided", "working_tree", "staged", "commit"] = "provided"
    diff_text: str | None = Field(default=None, max_length=MAX_DIFF)
    file_path: str | None = None
    revision: str = "HEAD"

class CodebaseSearchArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=120)
    file_pattern: str = "*"
    max_results: int = Field(default=15, ge=1, le=30)
    case_sensitive: bool = False

def _safe_path(path):
    if not path or chr(0) in path:
        raise ValueError("Invalid relative path")
    p = path.replace("\\", "/")
    if p.startswith("/") or ":" in p or ".." in PurePosixPath(p).parts:
        raise ValueError("Path must stay within repository")
    return p

def _private(name):
    parts = PurePosixPath(str(name).replace("\\", "/")).parts
    if not parts:
        return True
    return (any(p in BLOCKED or p.startswith(".") for p in parts[:-1])
            or parts[-1].startswith(".")
            or parts[-1].lower() in {"credentials.json", "secrets.json", "id_rsa", "id_ed25519"}
            or parts[-1].lower().endswith((".pem", ".key", ".p12")))


def _private_patch(name):
    """Allow public configuration patches without relaxing filesystem search."""
    normalized = str(name).replace("\\", "/")
    posix = PurePosixPath(normalized)
    parts = posix.parts
    if not parts:
        return True
    if posix.name in {".env.example", ".env.sample", ".gitignore", ".dockerignore", ".gitattributes", ".editorconfig"}:
        # Public config is eligible only outside protected/hidden directories.
        return any(p in BLOCKED or p.startswith('.') for p in parts[:-1])
    if posix.name.endswith('.dockerignore'):
        return any(p in BLOCKED or p.startswith('.') for p in parts[:-1])
    if parts[-1].lower() == "secrets.toml":
        return True
    if len(parts) > 1 and parts[0] in {".github", ".streamlit"}:
        return _private("/".join(parts[1:]))
    return _private(normalized)

def _result(name, **fields):
    return {"success": True, "tool": name, **fields}

def _error(name, exc):
    return {"success": False, "tool": name, "error": str(exc)}

def git_diff_extractor(repo_root, source="provided", diff_text=None, file_path=None, revision="HEAD"):
    """Read unified git changes with file, hunk and added/removed line numbers."""
    name = "git_diff_extractor"
    try:
        root = Path(repo_root).resolve(strict=True)
        if file_path is not None:
            file_path = _safe_path(file_path)
            if _private(file_path):
                raise ValueError("Blocked private path")
        if source not in {"provided", "working_tree", "staged", "commit"}:
            raise ValueError("Unsupported diff source")
        if source == "provided":
            if diff_text is None:
                raise ValueError("Provide diff_text or supply it at registration")
            diff = diff_text
        else:
            if not re.fullmatch(r"[A-Za-z0-9_./~^{}-]{1,120}", revision) or revision.startswith("-"):
                raise ValueError("Invalid git revision")
            cmd = ["git", "--no-pager", "diff", "--no-ext-diff", "--no-color"]
            if source == "staged":
                cmd += ["--cached"]
            if source == "commit":
                cmd = ["git", "--no-pager", "show", "--format=", "--no-ext-diff", "--no-color", revision, "--"]
                if file_path:
                    cmd.append(file_path)
            elif file_path:
                cmd += ["--", file_path]
            proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=10, check=False)
            if proc.returncode:
                raise ValueError(proc.stderr.strip()[:500] or "git diff failed")
            diff = proc.stdout
        if len(diff) > MAX_DIFF:
            raise ValueError("Diff exceeds safe size limit")
        files = []
        for patched in parse_diff(diff):
            path = _safe_path(patched.path)
            hunks = [{"header": str(hunk).splitlines()[0],
                      "added": [{"line": line.target_line_no, "code": line.value.rstrip('\n')[:160]}
                                for line in hunk if line.is_added][:12],
                      "removed": [{"line": line.source_line_no, "code": line.value.rstrip('\n')[:400]}
                                  for line in hunk if line.is_removed][:12]}
                     for hunk in patched]
            files.append({"file_path": path,
                          "status": "added" if patched.is_added_file else "deleted" if patched.is_removed_file else "modified",
                          "hunks": hunks, "added_count": patched.added, "removed_count": patched.removed})
        skipped = [{"file_path": f["file_path"], "reason": "Protected/private path"}
                   for f in files if _private_patch(f["file_path"])]
        files = [f for f in files if (not file_path or f["file_path"] == file_path) and not _private_patch(f["file_path"])]
        output = _result(name, source=source, files=files[:8], file_count=len(files), truncated=len(files)>8, skipped_files=skipped)
        return output
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return _error(name, exc)

def codebase_search(repo_root, query, file_pattern="*", max_results=15, case_sensitive=False):
    """Find identifiers or literal code text and return file/line/snippet."""
    name = "codebase_search"
    try:
        root = Path(repo_root).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("Repository root is not directory")
        args = CodebaseSearchArgs(query=query, file_pattern=file_pattern, max_results=max_results, case_sensitive=case_sensitive)
        needle = args.query if args.case_sensitive else args.query.lower()
        matches, checked, scanned = [], 0, 0
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in BLOCKED and not d.startswith(".")]
            for filename in filenames:
                p = Path(dirpath) / filename
                rel = p.relative_to(root).as_posix()
                if _private(rel) or p.is_symlink() or not p.is_file() or p.suffix.lower() not in EXTS:
                    continue
                if not PurePosixPath(rel).match(args.file_pattern):
                    continue
                checked += 1
                if checked > 1200 or scanned > 12000000:
                    return _result(name, query=query, matches=matches, match_count=len(matches), truncated=True)
                size = p.stat().st_size
                if size > 512000:
                    continue
                scanned += size
                try:
                    lines = p.read_text(encoding="utf-8").splitlines()
                except (OSError, UnicodeError):
                    continue
                for number, line in enumerate(lines, 1):
                    hay = line if args.case_sensitive else line.lower()
                    if needle in hay:
                        matches.append({"file_path": rel, "line": number, "code": line[:160]})
                        if len(matches) >= args.max_results:
                            return _result(name, query=query, matches=matches, match_count=len(matches), truncated=True)
        return _result(name, query=query, matches=matches, match_count=len(matches), truncated=checked > 1200 or scanned > 12000000)
    except (OSError, ValueError, ValidationError) as exc:
        return _error(name, exc)

def register_task_b_tools(dispatcher, repo_root, supplied_diff=None):
    """Register the two B tools with Member A's ToolDispatcher."""
    root = Path(repo_root).resolve(strict=True)
    def read_diff(source="provided", diff_text=None, file_path=None, revision="HEAD"):
        return git_diff_extractor(root, source=source, diff_text=diff_text if diff_text is not None else supplied_diff, file_path=file_path, revision=revision)
    def search_code(query, file_pattern="*", max_results=15, case_sensitive=False):
        return codebase_search(root, query=query, file_pattern=file_pattern, max_results=max_results, case_sensitive=case_sensitive)
    dispatcher.register(name="git_diff_extractor", description=git_diff_extractor.__doc__, args_schema=GitDiffArgs, func=read_diff)
    dispatcher.register(name="codebase_search", description=codebase_search.__doc__, args_schema=CodebaseSearchArgs, func=search_code)
    return dispatcher
