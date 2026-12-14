"""One credential-mask policy for visible code excerpts and conversations."""

import re

SECRET = re.compile(r"(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]{20,}|Bearer\s+[A-Za-z0-9_.-]{20,}")


def redact(text):
    return SECRET.sub('[ĐÃ CHE KHÓA]', text)
