"""Leaf-level helpers shared by every LAAP subsystem.

Nothing in this module imports from ``laap_kernel.agi.kernel``; it must stay a leaf so
that domain packages can use it without creating import cycles.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Iterable, List

__all__ = [
    "canonical_json",
    "clamp",
    "finite",
    "is_cjk",
    "jaccard",
    "new_event_id",
    "new_id",
    "new_memory_id",
    "sha256_text",
    "short_hash",
    "tokenize",
    "utc_iso",
]

_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


def clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    """Clamp ``value`` into ``[lo, hi]``.

    Non-finite input is a programming error, not something to silently clamp:
    ``NaN`` would otherwise pass through ``min``/``max`` comparisons.
    """
    x = float(value)
    if not math.isfinite(x):
        raise ValueError(f"non-finite value: {value!r}")
    return max(lo, min(hi, x))


def finite(value: float, name: str = "value") -> float:
    """Return ``value`` as float, raising ``ValueError`` when it is NaN or inf."""
    x = float(value)
    if not math.isfinite(x):
        raise ValueError(f"{name} must be finite, got {value!r}")
    return x


def canonical_json(data: Any) -> str:
    """Deterministic JSON: sorted keys, no padding, NaN rejected."""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def short_hash(text: str, length: int = 16) -> str:
    return sha256_text(text)[:length]


def new_id(prefix: str, length: int = 12) -> str:
    """Short readable id, e.g. ``act_3f9a1c2b7d4e``."""
    return f"{prefix}_{uuid.uuid4().hex[:length]}"


def new_event_id() -> str:
    """Event ids keep the 32-hex form used by earlier logs."""
    return f"evt_{uuid.uuid4().hex}"


def new_memory_id() -> str:
    """Memory ids keep the 32-hex form used by earlier snapshots."""
    return f"mem_{uuid.uuid4().hex}"


def is_cjk(ch: str) -> bool:
    code = ord(ch)
    return 0x3400 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF


def tokenize(text: str) -> List[str]:
    """Language-light tokenizer.

    Latin words are lowercased whole words. CJK runs become character bigrams
    (single characters when the run has length one), which is discriminative
    enough for novelty and recall scoring without a segmentation dependency.
    """
    if not text:
        return []
    tokens: List[str] = []
    for match in _WORD_RE.finditer(text):
        tokens.append(match.group(0).lower())
    for match in _CJK_RE.finditer(text):
        run = match.group(0)
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


def jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    left = set(a)
    right = set(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def utc_iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(timespec="milliseconds")
