"""Deployment-owned review skills; PR content cannot select arbitrary skill files."""

import hashlib
from pathlib import Path

SKILLS = ('diff-review', 'convention-check')
ROOT = Path(__file__).parent


def load_review_skills():
    return [(name, (ROOT / name / 'SKILL.md').read_text(encoding='utf-8')) for name in SKILLS]


def skill_fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()
