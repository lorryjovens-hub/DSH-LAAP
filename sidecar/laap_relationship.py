"""Unified relationship clock.

The bond module used to reset ``first_seen`` whenever ``Bond.touch`` thought
the user name was missing, which made "相识 0 天" while cultivation remembered
19 days. This module derives one relationship start from the earliest reliable
evidence (persisted LAAP value, cultivation first_seen, bond first_seen) and
repairs the bond file without inventing history.
"""
from __future__ import annotations

import time
import json
import os
from datetime import date, datetime
from pathlib import Path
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


class RelationshipKernel:
    """Structured, persistent relationship timeline (user-owned, model-independent)."""

    SCHEMA = "laap.relationship.v1"

    def __init__(self, path: Path):
        self.path = Path(path)
        self.error = ""
        self.data: Dict[str, Any] = {
            "schema": self.SCHEMA, "since": 0.0, "user_name": "朋友",
            "stage": "", "closeness": 0.0, "interactions": 0,
            "events": [], "preferences": [], "boundaries": [],
        }
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return
        if isinstance(loaded, dict) and loaded.get("schema") == self.SCHEMA:
            self.data.update(loaded)
            if not isinstance(self.data.get("events"), list):
                self.data["events"] = []
        else:
            self.error = "unsupported relationship kernel schema"

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    def add_event(self, kind: str, text: str, *, source: str = "user_said",
                  ts: Optional[float] = None, meta: Optional[Dict[str, Any]] = None) -> bool:
        text = str(text or "").strip()[:300]
        kind = str(kind or "note")[:30]
        if not text:
            return False
        events = self.data.setdefault("events", [])
        if any(item.get("kind") == kind and item.get("text") == text for item in events[-100:]):
            return False
        events.append({"ts": round(float(ts if ts is not None else time.time()), 3),
                       "kind": kind, "text": text, "source": str(source or "")[:30],
                       "meta": meta if isinstance(meta, dict) else {}})
        self.data["events"] = events[-300:]
        self._save()
        return True

    def ensure(self, *, since: float, user_name: str = "朋友",
               bond: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        changed = False
        since = float(since or 0.0)
        if since > 0:
            current = float(self.data.get("since") or 0.0)
            if current <= 0 or since < current:
                self.data["since"] = since
                changed = True
        if user_name and self.data.get("user_name") != user_name:
            self.data["user_name"] = user_name
            changed = True
        if isinstance(bond, dict):
            for key, target in (("attachment_stage", "stage"), ("bond_level", "closeness"),
                                ("total_interactions", "interactions")):
                value = bond.get(key)
                if value is not None and self.data.get(target) != value:
                    self.data[target] = value
                    changed = True
            for milestone in (bond.get("milestones") or []):
                text = str(milestone or "").strip()
                if not text:
                    continue
                existing = {item.get("text") for item in self.data.get("events", [])}
                if text not in existing:
                    self.data.setdefault("events", []).append({
                        "ts": round(time.time(), 3), "kind": "milestone",
                        "text": text[:300], "source": "bond", "meta": {},
                    })
                    changed = True
        if changed:
            self.data["events"] = self.data.get("events", [])[-300:]
            self._save()
        return self.summary()

    def recent_events(self, limit: int = 5) -> list:
        return list(self.data.get("events") or [])[-max(1, min(20, int(limit or 5))):]

    def line(self) -> str:
        days = days_since(float(self.data.get("since") or 0.0))
        stage = str(self.data.get("stage") or "初识")
        closeness = float(self.data.get("closeness") or 0.0)
        events = len(self.data.get("events") or [])
        return (f"相识 {days} 天，{stage}（亲密度 {closeness:.0f}/100），"
                f"关系时间线 {events} 条")

    def summary(self) -> Dict[str, Any]:
        data = self.data
        return {
            "available": True, "schema": self.SCHEMA,
            "since": round(float(data.get("since") or 0.0), 3),
            "days": days_since(float(data.get("since") or 0.0)),
            "user_name": data.get("user_name"),
            "stage": data.get("stage"), "closeness": data.get("closeness"),
            "interactions": data.get("interactions"),
            "events_count": len(data.get("events") or []),
            "recent_events": self.recent_events(3),
            "line": self.line(), "error": self.error,
        }
