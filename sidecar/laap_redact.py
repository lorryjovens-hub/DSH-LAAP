"""Secret redaction at surfacing boundaries.

Memory can outlive the moment when a credential was pasted. This utility is
applied where memory is surfaced (recall results, attention broadcast, working
memory injection) and where stream frames are stored — not as a substitute for
rotating leaked credentials or scrubbing raw stores.
"""
from __future__ import annotations

import re
from typing import Any

PATTERNS = [
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "[REDACTED_GITHUB_PAT]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"sk-[A-Za-z0-9_-]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._-]{16,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(password|passwd|pwd|api[_-]?key|secret[_-]?key|token)\b"
                r"(\s*[:=]\s*)[^\s,;]{6,}"), r"\1\2[REDACTED]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
                re.S), "[REDACTED_PRIVATE_KEY]"),
]


def redact_sensitive(text: Any) -> str:
    value = str(text or "")
    for pattern, replacement in PATTERNS:
        value = pattern.sub(replacement, value)
    return value
