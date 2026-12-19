"""Memory provenance: who or what a memory came from, never just its text.

Only hashes and source labels are stored here (not the memory content), so the
provenance ledger can be exported and audited without duplicating sensitive
data. Sources:

    user_said          the user stated it in conversation
    tool_verified      an independent tool/ground-truth check supports it
    external_verified  a named external source was verified
    self_inferred      the model's own inference / reflection

A hash answers "which content" but is not authentication. Callers still own
the original memory store; this ledger supplies traceability and counts.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SOURCES = ("user_said", "tool_verified", "external_verified", "self_inferred")
VERIFIED_SOURCES = ("tool_verified", "external_verified")


def normalize_source(source: Any) -> str:
    value = str(source or "").strip().lower()
    return value if value in SOURCES else "self_inferred"


def content_hash(content: Any) -> str:
    return hashlib.sha256(str(content or "").encode("utf-8")).hexdigest()[:16]


class ProvenanceStore:
    """Append-only provenance ledger for memory writes."""

    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "provenance"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "records.jsonl"
        self.counts: Dict[str, int] = {source: 0 for source in SOURCES}
        self.recent: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            if not self.path.exists():
                return
            for line in self.path.read_text(encoding="utf-8").splitlines()[-2000:]:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                source = normalize_source(entry.get("source"))
                self.counts[source] = self.counts.get(source, 0) + 1
                self.recent.append(entry)
            self.recent = self.recent[-12:]
        except Exception:  # noqa: BLE001
            self.counts = {source: 0 for source in SOURCES}
            self.recent = []

    def record(self, content: Any, source: str = "self_inferred", *,
               ref: str = "", note: str = "", at: Optional[float] = None) -> Dict[str, Any]:
        """Record provenance for one memory write; content is hashed, not stored."""
        source = normalize_source(source)
        entry = {
            "at": round(float(at if at is not None else time.time()), 3),
            "source": source,
            "verified": source in VERIFIED_SOURCES,
            "hash": content_hash(content),
            "ref": str(ref or "")[:120],
            "note": str(note or "")[:120],
        }
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
        self.counts[source] = self.counts.get(source, 0) + 1
        self.recent = (self.recent + [entry])[-12:]
        return entry

    def summary(self) -> Dict[str, Any]:
        """Small contract-safe summary: counts, verified total, recent labels."""
        counts = {source: int(self.counts.get(source, 0)) for source in SOURCES}
        return {
            "counts": counts,
            "total": sum(counts.values()),
            "verified": sum(counts[source] for source in VERIFIED_SOURCES),
            "recent": [
                {"source": item.get("source"), "hash": item.get("hash"), "at": item.get("at"),
                 "verified": bool(item.get("verified"))}
                for item in self.recent[-3:]
            ],
        }

    def lookup(self, content: Any, limit: int = 5) -> List[Dict[str, Any]]:
        """Return provenance records matching a content hash (content is not required)."""
        wanted = content_hash(content)
        same = [item for item in self.recent if item.get("hash") == wanted]
        if same:
            return same[-limit:]
        try:
            if self.path.exists():
                hits = []
                for line in self.path.read_text(encoding="utf-8").splitlines():
                    if wanted in line:
                        try:
                            entry = json.loads(line)
                        except Exception:  # noqa: BLE001
                            continue
                        if entry.get("hash") == wanted:
                            hits.append(entry)
                return hits[-limit:]
        except Exception:  # noqa: BLE001
            pass
        return []
