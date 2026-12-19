"""Unified relationship clock.

The bond module used to reset ``first_seen`` whenever ``Bond.touch`` thought
the user name was missing, which made "相识 0 天" while cultivation remembered
19 days. This module derives one relationship start from the earliest reliable
evidence (persisted LAAP value, cultivation first_seen, bond first_seen) and
repairs the bond file without inventing history.
"""
from __future__ import annotations

import time
from datetime import date, datetime
from typing import Any, Dict, Optional

TOLERANCE_SECONDS = 86400.0


def parse_iso(value: Any) -> float:
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except Exception:  # noqa: BLE001
        return 0.0


def relationship_since(*, persisted: float = 0.0, cultivation: float = 0.0,
                       bond_first_seen: Any = "", now: Optional[float] = None) -> float:
    """Earliest positive evidence of when the relationship began."""
    candidates = []
    for value in (persisted, cultivation):
        try:
            number = float(value or 0.0)
        except (TypeError, ValueError):
            number = 0.0
        if number > 0:
            candidates.append(number)
    bond_epoch = parse_iso(bond_first_seen)
    if bond_epoch > 0:
        candidates.append(bond_epoch)
    if not candidates:
        return float(now if now is not None else time.time())
    return min(candidates)


def days_since(since: float, now: Optional[float] = None) -> int:
    """Inclusive calendar days, matching cultivation's life_line accounting."""
    try:
        started = float(since or 0.0)
    except (TypeError, ValueError):
        started = 0.0
    if started <= 0:
        return 0
    current = float(now if now is not None else time.time())
    try:
        first_day = date.fromtimestamp(started).toordinal()
        now_day = date.fromtimestamp(current).toordinal()
        return max(1, now_day - first_day + 1)
    except (OSError, OverflowError, ValueError):
        return max(1, int((current - started) // 86400.0) + 1)


def repair_bond_clock(bond_mod: Any, since: float, user_name: str = "朋友",
                      now: Optional[float] = None) -> Dict[str, Any]:
    """Repair a bond file whose first_seen was reset, preserving interaction data."""
    now = float(now if now is not None else time.time())
    result: Dict[str, Any] = {"available": bool(bond_mod), "repaired": False,
                              "initialized": False, "days": days_since(since, now),
                              "first_seen": ""}
    if bond_mod is None:
        return result
    try:
        bond = None
        if hasattr(bond_mod, "load_bond"):
            bond = bond_mod.load_bond()
        if not isinstance(bond, dict) or not bond:
            if hasattr(bond_mod, "init_bond"):
                bond = bond_mod.init_bond(user_name) or {}
                result["initialized"] = True
            if not isinstance(bond, dict):
                bond = {}
        old_first = str(bond.get("first_seen") or "")
        old_epoch = parse_iso(old_first)
        target = datetime.fromtimestamp(float(since)).isoformat()
        if not old_first or old_epoch <= 0 or abs(old_epoch - float(since)) > TOLERANCE_SECONDS:
            bond["first_seen"] = target
            bond["total_days_known"] = days_since(since, now)
            bond["last_seen"] = bond.get("last_seen") or datetime.fromtimestamp(now).isoformat()
            result["repaired"] = True
        if not bond.get("user_name"):
            bond["user_name"] = user_name
            result["repaired"] = True
        if result["repaired"] and hasattr(bond_mod, "save_bond"):
            bond_mod.save_bond(bond)
        result["first_seen"] = str(bond.get("first_seen") or target)
        result["days"] = int(bond.get("total_days_known") or days_since(since, now))
    except Exception as exc:  # noqa: BLE001
        result["error"] = repr(exc)
    return result
