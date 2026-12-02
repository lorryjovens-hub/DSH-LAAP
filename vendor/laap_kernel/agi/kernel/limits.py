"""Size limits: nothing in the log may grow with the size of what the world sends.

The event log is read in full at every boot and hashed after every transition,
and the hot state is copied and diffed on each of them. So a two-megabyte
perception must not become a two-megabyte record. :class:`KernelLimits` says
how much of one thing the kernel keeps, and what happens beyond it:

* **context the kernel only needs to see** (a perception) is *shortened*, and
  the result says so;
* **data somebody asked the kernel to keep** (a memory, a goal, a capability,
  the arguments of an action) is *refused*. A memory cut short would be a
  false memory; a goal cut short would be a different goal.

Large documents belong outside the kernel. The kernel keeps a reference.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, fields
from typing import Any, Dict, Tuple

from laap_kernel.agi.common import canonical_json
from laap_kernel.agi.errors import ConfigError

__all__ = ["KernelLimits", "json_size", "require_size", "shorten"]

#: The marker added to content that was shortened, with the size it had before.
TRUNCATED_KEY = "_truncated_bytes"


@dataclass(frozen=True)
class KernelLimits:
    """Bytes of canonical JSON per item. A deployment setting, not part of the log."""

    perception_bytes: int = 8192
    memory_bytes: int = 65536
    goal_bytes: int = 8192
    capability_bytes: int = 4096
    action_bytes: int = 32768

    def __post_init__(self) -> None:
        for spec in fields(self):
            value = int(getattr(self, spec.name))
            if value < 256:
                raise ConfigError(f"{spec.name} must be at least 256 bytes, got {value}")


def json_size(value: Any) -> int:
    """Size of ``value`` as the kernel would store it, in bytes of UTF-8."""
    return len(canonical_json(value).encode("utf-8"))


def shorten(content: Dict[str, Any], limit: int) -> Tuple[Dict[str, Any], int]:
    """Shorten a mapping until its canonical JSON fits in ``limit`` bytes.

    Returns the (possibly shortened) mapping and the size the original had.
    The result is a pure function of the input and the limit, so the same
    perception is always shortened the same way. Strings are cut, lists keep
    their first items, numbers and booleans are kept as they are.
    """
    original = json_size(content)
    if original <= limit:
        return content, original
    budget = limit
    for _ in range(32):  # each round at least halves the budget, so this always ends
        candidate = _shrink(copy.deepcopy(content), budget)
        candidate[TRUNCATED_KEY] = original
        if json_size(candidate) <= limit:
            return candidate, original
        budget = max(budget // 2, 32)
    fallback = {"text": str(content.get("text", ""))[: max(limit // 8, 16)], TRUNCATED_KEY: original}
    return fallback, original


def _shrink(value: Any, budget: int) -> Any:
    if isinstance(value, str):
        return value[:budget]
    if isinstance(value, list):
        share = max(budget // 8, 8)
        return [_shrink(item, share) for item in value[: max(budget // (share + 2), 1)]]
    if isinstance(value, dict):
        share = max(budget // max(len(value), 1), 32)
        return {str(key): _shrink(item, share) for key, item in value.items()}
    return value  # numbers, booleans and null: already small


def require_size(value: Any, limit: int, what: str, advice: str) -> None:
    """Refuse a value that does not fit: raising is honest, cutting it short would not be."""
    size = json_size(value)
    if size > limit:
        raise ConfigError(f"{what}: {size} bytes, the limit is {limit}. {advice}")
