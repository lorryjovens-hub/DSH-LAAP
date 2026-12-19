"""Belief maintenance v1 — provenance-weighted beliefs with temporal validity.

RAG stores text; a belief has a subject/predicate/object, a source authority,
a valid time interval and a supersession history. Only functional predicates
(name/birthday/location/...) are treated as single-valued by default; relations
such as “likes” may legitimately have several objects. A newer fact with equal
or higher source authority supersedes the old one; a weaker source is recorded
as an unresolved conflict instead of silently overwriting the stronger belief.

Theory grounding: truth maintenance / belief revision, source credibility,
and temporal validity — the minimum needed for remembering that a fact changed
rather than accumulating contradictory RAG chunks forever.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from laap_redact import redact_sensitive

SCHEMA = "laap.beliefs.v1"
SOURCE_AUTHORITY = {"self_inferred": 1, "tool_verified": 2,
                    "external_verified": 3, "user_said": 4}
FUNCTIONAL_PREDICATES = {
    "name", "nickname", "called", "birthday", "age", "location", "located_in",
    "address", "owner", "token", "password", "名字", "昵称", "叫", "生日", "年龄",
    "位于", "住址", "地址", "职业", "身份", "token值",
}


def _norm(value: Any) -> str:
    return " ".join(str(value or "").split()).strip()


def _key(subject: str, predicate: str) -> str:
    return f"{subject.casefold()}::{predicate.casefold()}"


class BeliefStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.error = ""
        self.beliefs: List[Dict[str, Any]] = []
        self._load()

    # ── persistence ────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return
        if not isinstance(loaded, dict) or loaded.get("schema") != SCHEMA:
            self.error = "unsupported beliefs schema"
            return
        self.beliefs = [b for b in (loaded.get("beliefs") or []) if isinstance(b, dict)][-500:]

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"schema": SCHEMA, "updated": round(time.time(), 3),
                       "beliefs": self.beliefs[-500:]}
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    # ── assertion / revision ───────────────────────────────────────────
    def assert_fact(self, subject: Any, predicate: Any, object_: Any, *,
                    source: str = "self_inferred", confidence: Optional[float] = None,
                    at: Optional[float] = None, functional: Optional[bool] = None,
                    note: str = "") -> Dict[str, Any]:
        now = float(at if at is not None else time.time())
        subject_s = redact_sensitive(_norm(subject))[:120]
        predicate_s = redact_sensitive(_norm(predicate))[:120]
        object_s = redact_sensitive(_norm(object_))[:240]
        source = source if source in SOURCE_AUTHORITY else "self_inferred"
        if not subject_s or not predicate_s or not object_s:
            return {"action": "invalid", "error": "subject/predicate/object required"}
        authority = SOURCE_AUTHORITY[source]
        if confidence is None:
            confidence = {"user_said": 0.9, "external_verified": 0.85,
                          "tool_verified": 0.8, "self_inferred": 0.6}[source]
        confidence = max(0.0, min(1.0, float(confidence)))
        verified = source in ("tool_verified", "external_verified")
        if functional is None:
            functional = predicate_s.casefold() in FUNCTIONAL_PREDICATES
        active = [b for b in self.beliefs if b.get("status") == "active"]
        same = [b for b in active
                if _key(b.get("subject", ""), b.get("predicate", "")) == _key(subject_s, predicate_s)]
        exact = [b for b in same if str(b.get("object") or "") == object_s]
        if exact:
            belief = exact[0]
            belief["confidence"] = round(max(float(belief.get("confidence") or 0), confidence), 3)
            if authority > int(belief.get("authority") or 0):
                belief["source"] = source
                belief["authority"] = authority
                belief["verified"] = verified
            belief["updated_at"] = round(now, 3)
            belief["evidence_count"] = int(belief.get("evidence_count") or 1) + 1
            if note:
                belief.setdefault("notes", []).append(str(note)[:160])
            self._save()
            return {"action": "strengthened", "belief": belief, "conflicts": []}
        conflicts = [b for b in same if str(b.get("object") or "") != object_s] if functional else []
        belief_id = "bel-" + hashlib.sha1(
            f"{_key(subject_s, predicate_s)}::{object_s}".encode("utf-8")).hexdigest()[:12]
        belief: Dict[str, Any] = {
            "id": belief_id, "subject": subject_s, "predicate": predicate_s,
            "object": object_s, "source": source, "authority": authority,
            "verified": verified, "confidence": round(confidence, 3),
            "valid_from": round(now, 3), "valid_until": None,
            "status": "active", "superseded_by": None, "supersedes": [],
            "conflicts": [], "evidence_count": 1, "notes": [str(note)[:160]] if note else [],
            "created_at": round(now, 3), "updated_at": round(now, 3),
            "functional": bool(functional),
        }
        if conflicts:
            strongest = max(int(b.get("authority") or 0) for b in conflicts)
            if authority < strongest:
                belief["status"] = "conflict"
                belief["conflicts"] = [b.get("id") for b in conflicts]
                for other in conflicts:
                    other.setdefault("conflicts", []).append(belief_id)
                self.beliefs.append(belief)
                self._save()
                return {"action": "conflict_kept_old", "belief": belief,
                        "conflicts": [b.get("id") for b in conflicts]}
            for old in conflicts:
                old["status"] = "superseded"
                old["superseded_by"] = belief_id
                old["valid_until"] = round(now, 3)
                old["updated_at"] = round(now, 3)
                belief["supersedes"].append(old.get("id"))
            belief["conflicts"] = [b.get("id") for b in conflicts]
            self.beliefs.append(belief)
            self._save()
            return {"action": "superseded", "belief": belief,
                    "superseded": belief["supersedes"]}
        self.beliefs.append(belief)
        self.beliefs = self.beliefs[-500:]
        self._save()
        return {"action": "added", "belief": belief, "conflicts": []}

    def retract(self, *, belief_id: str = "", subject: str = "", predicate: str = "",
                object_: str = "", reason: str = "", at: Optional[float] = None) -> Dict[str, Any]:
        now = float(at if at is not None else time.time())
        removed = []
        for belief in self.beliefs:
            if belief.get("status") not in ("active", "conflict"):
                continue
            match = False
            if belief_id and belief.get("id") == belief_id:
                match = True
            elif subject and predicate and (not object_ or str(belief.get("object")) == str(object_)):
                match = (_key(belief.get("subject", ""), belief.get("predicate", ""))
                         == _key(subject, predicate))
            if not match:
                continue
            belief["status"] = "retracted"
            belief["valid_until"] = round(now, 3)
            belief["retracted_reason"] = str(reason or "")[:160]
            belief["updated_at"] = round(now, 3)
            removed.append(belief.get("id"))
        if removed:
            self._save()
        return {"action": "retracted" if removed else "not_found", "retracted": removed}

    # ── queries ────────────────────────────────────────────────────────
    def active(self, subject: str = "", predicate: str = "") -> List[Dict[str, Any]]:
        out = []
        for belief in self.beliefs:
            if belief.get("status") != "active":
                continue
            if subject and str(belief.get("subject")) != subject:
                continue
            if predicate and str(belief.get("predicate")) != predicate:
                continue
            out.append(belief)
        return out

    def as_of(self, ts: float) -> List[Dict[str, Any]]:
        """Beliefs whose valid interval covers ts (historical reconstruction)."""
        out = []
        for belief in self.beliefs:
            start = float(belief.get("valid_from") or 0.0)
            end = belief.get("valid_until")
            if start <= float(ts) and (end is None or float(end) > float(ts)):
                out.append(belief)
        return out

    def unresolved_conflicts(self) -> List[Dict[str, Any]]:
        return [b for b in self.beliefs if b.get("status") == "conflict"]

    def summary(self) -> Dict[str, Any]:
        counts: Dict[str, int] = {}
        for belief in self.beliefs:
            status = str(belief.get("status") or "active")
            counts[status] = counts.get(status, 0) + 1
        conflicts = self.unresolved_conflicts()
        conflict_brief = [{"id": b.get("id"), "subject": b.get("subject"),
                           "predicate": b.get("predicate"), "object": b.get("object"),
                           "conflicts": b.get("conflicts")} for b in conflicts[:5]]
        line = (f"信念：{counts.get('active', 0)} 条有效，"
                f"{counts.get('superseded', 0)} 条被更新，{len(conflicts)} 条待裁决冲突")
        return {
            "available": True, "schema": SCHEMA, "total": len(self.beliefs),
            "counts": counts, "active": counts.get("active", 0),
            "conflict": len(conflicts), "conflicts": conflict_brief,
            "line": line, "error": self.error,
        }
