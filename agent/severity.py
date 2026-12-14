"""Finding severity contract and compatibility with stored pre-contract findings."""

from typing import Literal

Severity = Literal['critical', 'major', 'minor', 'nit']
SEVERITY_ORDER = {'critical': 0, 'major': 1, 'minor': 2, 'nit': 3}
SEVERITY_LABELS = {'critical': 'Nghiêm trọng', 'major': 'Lỗi lớn', 'minor': 'Lỗi nhỏ', 'nit': 'Góp ý nhỏ'}
LEGACY_SEVERITIES = {'warning': 'major', 'info': 'minor'}


def normalize_severity(value):
    if not isinstance(value, str):
        raise ValueError('Severity phải là critical, major, minor hoặc nit.')  # noqa: TRY004 -- Pydantic converts ValueError to schema feedback
    value = value.strip().lower()
    return LEGACY_SEVERITIES.get(value, value)


def severity_rank(value):
    return SEVERITY_ORDER.get(normalize_severity(value), len(SEVERITY_ORDER))
