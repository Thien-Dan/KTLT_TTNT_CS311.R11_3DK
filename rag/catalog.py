"""Validate local rule chunks before indexing or exposing them to the agent."""

import hashlib
import json
from datetime import date
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

from rag.project_knowledge import PROJECT_SOURCE, load_project_knowledge

DEFAULT_CATALOG = Path(__file__).resolve().parent.parent / "knowledge_base"
OFFICIAL_HOSTS = {
    "cwe.mitre.org", "owasp.org", "cheatsheetseries.owasp.org",
    "peps.python.org", "google.github.io", "docs.python.org", "www.typescriptlang.org",
}


def validate_source_url(value: str) -> str:
    parsed = urlparse(value)
    project = (value.startswith(PROJECT_SOURCE) and parsed.path.endswith('.md') and '\\' not in unquote(parsed.path)
               and not any(part in {'.', '..'} for part in unquote(parsed.path).split('/')))
    if (parsed.scheme != "https" or (parsed.hostname not in OFFICIAL_HOSTS and not project)
            or parsed.username or parsed.password or parsed.port not in (None, 443)):
        raise ValueError("Source must point to an official HTTPS source or the team's knowledge documents")
    return value


def rule_applies(rule: dict, file_path: str) -> bool:
    """Apply declared metadata; exceptions remain part of the rule for the reviewer."""
    normalized = file_path.replace("\\", "/")
    languages = rule.get('languages', ['any'])
    suffix = Path(normalized).suffix.lower()
    language = 'python' if suffix == '.py' else 'typescript' if suffix in {'.ts', '.tsx', '.mts', '.cts'} else suffix.lstrip('.')
    if 'any' not in languages and language not in languages:
        return False
    return not rule.get('paths') or any(
        fnmatchcase(normalized, pattern) or (pattern.startswith('**/') and fnmatchcase(normalized, pattern[3:]))
        for pattern in rule['paths'])


class RuleChunk(BaseModel):
    """One independently citable guideline, rather than an arbitrary text slice."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    severity: Literal["critical", "warning", "info"]
    title: str = Field(min_length=1)
    standard: str = Field(min_length=1)
    url: str
    excerpt: str = Field(min_length=1)
    pattern_description: str = ""
    remediation: str = ""
    keywords: str = ""
    languages: list[str] = Field(default_factory=lambda: ["any"])
    group: str = ''
    paths: list[str] = Field(default_factory=list)
    applies_when: str = ""
    false_positive_notes: str = ""
    bad_example: str = ""
    good_example: str = ""
    source_version: str = ""
    reviewed_at: date | None = None
    content_kind: Literal["curated_summary", "project_rule", "project_context"] = "curated_summary"

    _url = field_validator("url")(validate_source_url)


class RuleCatalog:
    def __init__(self, path: str | Path = DEFAULT_CATALOG, *, knowledge_path: str | Path | None = None) -> None:
        path = Path(path)
        paths = sorted(path.glob("*.json")) if path.is_dir() else [path]
        self.rules: list[dict] = []
        self.by_id: dict[str, dict] = {}
        items = []
        for source in paths:
            data = json.loads(source.read_text(encoding="utf-8"))
            if not isinstance(data, list):
                raise TypeError(f"Catalog must be a JSON list: {source.name}")
            items.extend(data)
        if knowledge_path is not None:
            items.extend(load_project_knowledge(knowledge_path))
        for item in items:
            rule = RuleChunk.model_validate(item).model_dump(mode="json")
            if rule["rule_id"] in self.by_id:
                raise ValueError(f"Duplicate rule: {rule['rule_id']}")
            self.rules.append(rule)
            self.by_id[rule["rule_id"]] = rule
        if not self.rules:
            raise ValueError("Knowledge catalog must contain at least one rule")
        self.fingerprint = hashlib.sha256(json.dumps(
            self.rules, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
