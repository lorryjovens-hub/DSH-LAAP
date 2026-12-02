"""JSON change operations.

Every committed transition stores the difference between the state before and
after as a list of ``set`` / ``delete`` operations. Replaying the operations of
a record onto the previous state reproduces ``state_after`` exactly, which is
what makes the event log the single source of truth (design doc §3-4).

Rules kept deliberately small:

* dict vs dict  -> recurse per key
* anything else -> one atomic ``set`` when unequal (lists included, they are short)

List indices therefore never appear in a path except through whole-list
replacement, which avoids the re-indexing hazards of patch-style diffs.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List, Sequence

Op = Dict[str, Any]
Path = Sequence[Any]

__all__ = ["Op", "apply_ops", "diff", "ops_summary"]


def diff(before: Any, after: Any, path: Path = ()) -> List[Op]:
    """Return the operations that turn ``before`` into ``after``."""
    if before == after:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        ops: List[Op] = []
        for key in before:
            if key not in after:
                ops.append({"op": "delete", "path": [*path, key]})
        for key, value in after.items():
            if key not in before:
                # Copy: the document the caller keeps must not be able to change the operation later.
                ops.append({"op": "set", "path": [*path, key], "value": deepcopy(value)})
            else:
                ops.extend(diff(before[key], value, (*path, key)))
        return ops
    return [{"op": "set", "path": list(path), "value": deepcopy(after)}]


def apply_ops(document: Any, ops: Sequence[Op]) -> Any:
    """Apply ``ops`` to a copy of ``document`` and return the new document."""
    out = deepcopy(document)
    for op in ops:
        out = _apply_one(out, op)
    return out


def _apply_one(document: Any, op: Op) -> Any:
    path = list(op.get("path", []))
    kind = op.get("op")
    if kind not in ("set", "delete"):
        raise ValueError(f"unknown op: {kind!r}")
    if not path:
        return deepcopy(op["value"]) if kind == "set" else None
    parent = _descend(document, path[:-1], create=(kind == "set"))
    key = path[-1]
    if parent is None:
        if kind == "delete":
            return document
        raise KeyError(f"cannot create root container for path {path!r}")
    if isinstance(parent, list):
        if not isinstance(key, int):
            raise KeyError(f"list index must be int, got {key!r}")
        if kind == "set":
            if key == len(parent):
                parent.append(deepcopy(op["value"]))
            elif 0 <= key < len(parent):
                parent[key] = deepcopy(op["value"])
            else:
                raise IndexError(f"list index out of range: {key}")
        elif 0 <= key < len(parent):
            del parent[key]
    elif isinstance(parent, dict):
        if kind == "set":
            parent[key] = deepcopy(op["value"])
        else:
            parent.pop(key, None)
    else:
        raise TypeError(f"cannot descend into {type(parent).__name__} at path {path!r}")
    return document


def _descend(document: Any, path: Path, create: bool) -> Any:
    node = document
    for key in path:
        if isinstance(node, list):
            if not isinstance(key, int) or not (0 <= key < len(node)):
                return None
            node = node[key]
        elif isinstance(node, dict):
            if key not in node:
                if not create:
                    return None
                node[key] = {}
            node = node[key]
        else:
            return None
    return node


def ops_summary(ops: Sequence[Op]) -> Dict[str, int]:
    """Count changed top-level keys; used for human-readable status output."""
    counts: Dict[str, int] = {}
    for op in ops:
        path = op.get("path", [])
        head = str(path[0]) if path else "(root)"
        counts[head] = counts.get(head, 0) + 1
    return counts
