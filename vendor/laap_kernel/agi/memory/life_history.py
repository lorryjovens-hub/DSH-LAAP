"""Episodic memory with evidence grades, revision chains and contradiction checks.

Items are stored in the ``memory`` ledger (a projection rebuilt from the event
log), never in hot state. ``LifeHistoryStore`` is therefore a *view* with an
index-free scoring function: it reads the ledger and returns
:class:`MemoryItem` objects.

Three things the first version of this package lacked are explicit here:

* **evidence grade** -- an observed outcome, an inference made by the system, a
  report from a user and an untested hypothesis are not the same kind of claim;
* **revision** -- a corrected memory supersedes the old one instead of silently
  overwriting it, so the history stays auditable;
* **contradiction detection** -- two live memories asserting different values
  for the same claim about the same subject are surfaced, not averaged away.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, fields
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from laap_kernel.agi.common import clamp, new_memory_id, tokenize
from laap_kernel.agi.errors import KernelError
from laap_kernel.agi.kernel.projections import Ledger, LedgerOp

__all__ = ["GRADE_WEIGHT", "EvidenceGrade", "LifeHistoryStore", "MemoryItem", "MemoryKind"]


class MemoryKind(str, Enum):
    WORKING = "working"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PROCEDURAL = "procedural"
    AUTOBIOGRAPHICAL = "autobiographical"


class EvidenceGrade(str, Enum):
    """How a memory came to exist. Kept apart on purpose (paper ch. 10)."""

    OBSERVED = "observed"  # measured outcome of the system's own action
    INFERRED = "inferred"  # derived by the system from observations
    REPORTED = "reported"  # asserted by a user or another system, unverified
    HYPOTHESIS = "hypothesis"  # untested idea or guess


#: Upper bound on how much an item of that grade may be trusted.
GRADE_WEIGHT: Dict[EvidenceGrade, float] = {
    EvidenceGrade.OBSERVED: 1.0,
    EvidenceGrade.INFERRED: 0.8,
    EvidenceGrade.REPORTED: 0.7,
    EvidenceGrade.HYPOTHESIS: 0.5,
}

#: Content keys that describe the memory itself and are never treated as claims.
_META_KEYS = frozenset({"text", "summary", "description", "tokens", "title", "note", "reason"})


@dataclass
class MemoryItem:
    memory_id: str = field(default_factory=new_memory_id)
    content: Dict[str, Any] = field(default_factory=dict)
    kind: MemoryKind = MemoryKind.EPISODIC
    evidence: EvidenceGrade = EvidenceGrade.OBSERVED
    origin: str = "kernel"
    created_at: float = 0.0
    updated_at: float = 0.0
    salience: float = 0.5
    importance: float = 0.5
    confidence: float = 0.5
    tokens: List[str] = field(default_factory=list)
    goal_links: List[str] = field(default_factory=list)
    identity_links: List[str] = field(default_factory=list)
    causal_links: List[str] = field(default_factory=list)
    supersedes: str = ""
    superseded_by: str = ""
    revision: int = 0
    contradicts: List[str] = field(default_factory=list)
    access_count: int = 0
    last_accessed: float = 0.0
    source_event: str = ""
    consolidated: bool = False

    def __post_init__(self) -> None:
        self.kind = MemoryKind(self.kind)
        self.evidence = EvidenceGrade(self.evidence)

    # -- serialization ------------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["kind"] = self.kind.value
        data["evidence"] = self.evidence.value
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> MemoryItem:
        known = {f.name for f in fields(cls)}
        payload = {k: v for k, v in (data or {}).items() if k in known}
        item = cls(**payload)
        item.tokens = list(item.tokens or [])
        item.goal_links = list(item.goal_links or [])
        item.identity_links = list(item.identity_links or [])
        item.causal_links = list(item.causal_links or [])
        item.contradicts = list(item.contradicts or [])
        return item

    # -- derived ------------------------------------------------------------
    @property
    def live(self) -> bool:
        return not self.superseded_by

    @property
    def trust(self) -> float:
        """Confidence discounted by the evidence grade."""
        return round(clamp(self.confidence) * GRADE_WEIGHT.get(self.evidence, 0.5), 6)

    @property
    def text(self) -> str:
        content = self.content or {}
        for key in ("text", "summary", "description", "title"):
            value = content.get(key)
            if isinstance(value, str) and value:
                return value
        return " ".join(str(v) for v in content.values() if isinstance(v, (str, int, float)))

    def claims(self) -> Dict[str, Any]:
        """Atomic assertions this memory makes about its subject."""
        content = self.content or {}
        explicit = content.get("claims")
        if isinstance(explicit, dict):
            return dict(explicit)
        facts = content.get("facts")
        if isinstance(facts, dict):
            return dict(facts)
        # Claims are never guessed from loose fields: an episode's "success" is
        # not an assertion about the world and must not contradict another episode.
        return {}

    @property
    def subject(self) -> str:
        content = self.content or {}
        return str(content.get("subject", self.goal_links[0] if self.goal_links else ""))


def index_tokens(item: MemoryItem) -> List[str]:
    tokens = list(item.tokens)
    tokens.extend(tokenize(item.text))
    return sorted(set(tokens))


class LifeHistoryStore:
    """Read/scoring view over the ``memory`` ledger."""

    def __init__(self, max_items: int = 100_000) -> None:
        self.max_items = max(int(max_items), 1)
        self._ledger: Optional[Ledger] = None

    # -- wiring -------------------------------------------------------------
    def bind(self, ledger: Ledger) -> None:
        self._ledger = ledger

    @property
    def ledger(self) -> Ledger:
        if self._ledger is None:
            raise KernelError("memory store is not bound to a ledger")
        return self._ledger

    @property
    def items(self) -> List[MemoryItem]:
        return list(self.ledger.values())

    def __len__(self) -> int:
        return len(self.ledger)

    def get(self, memory_id: str) -> Optional[MemoryItem]:
        item = self.ledger.get(memory_id)
        return item if isinstance(item, MemoryItem) else None

    def by_kind(self, kind: MemoryKind) -> List[MemoryItem]:
        return [item for item in self.items if item.kind == kind]

    def by_goal(self, goal_id: str) -> List[MemoryItem]:
        return [item for item in self.items if goal_id in item.goal_links]

    # -- writing: staging only (the kernel commits the returned operations) --
    def stage(
        self,
        content: Dict[str, Any],
        kind: MemoryKind = MemoryKind.EPISODIC,
        *,
        evidence: EvidenceGrade = EvidenceGrade.OBSERVED,
        origin: str = "kernel",
        now: float = 0.0,
        salience: float = 0.5,
        importance: float = 0.5,
        confidence: float = 0.5,
        goal_links: Optional[Iterable[str]] = None,
        identity_links: Optional[Iterable[str]] = None,
        causal_links: Optional[Iterable[str]] = None,
        source_event: str = "",
    ) -> Tuple[MemoryItem, LedgerOp]:
        """Build a new memory and the ledger operation that would append it."""
        item = MemoryItem(
            content=dict(content),
            kind=MemoryKind(kind),
            evidence=EvidenceGrade(evidence),
            origin=origin,
            created_at=float(now),
            updated_at=float(now),
            salience=clamp(salience),
            importance=clamp(importance),
            confidence=clamp(confidence),
            goal_links=list(goal_links or []),
            identity_links=list(identity_links or []),
            causal_links=list(causal_links or []),
            source_event=source_event,
        )
        item.tokens = index_tokens(item)
        return item, LedgerOp("memory", "append", item.memory_id, item.to_dict())

    def stage_revision(
        self,
        old_id: str,
        content: Dict[str, Any],
        *,
        now: float,
        confidence: Optional[float] = None,
        evidence: Optional[EvidenceGrade] = None,
        reason: str = "",
    ) -> Tuple[MemoryItem, List[LedgerOp]]:
        """Correct a memory: the new item supersedes the old one, the old one stays."""
        old = self.get(old_id)
        if old is None:
            raise KernelError(f"cannot revise unknown memory {old_id!r}")
        if not old.live:
            raise KernelError(f"memory {old_id!r} was already superseded by {old.superseded_by!r}")
        revised = MemoryItem(
            content={**old.content, **dict(content), "revision_reason": reason},
            kind=old.kind,
            evidence=EvidenceGrade(evidence) if evidence else old.evidence,
            origin=old.origin,
            created_at=float(now),
            updated_at=float(now),
            salience=max(old.salience, 0.5),
            importance=old.importance,
            confidence=clamp(confidence) if confidence is not None else old.confidence,
            goal_links=list(old.goal_links),
            identity_links=list(old.identity_links),
            causal_links=list(old.causal_links),
            supersedes=old.memory_id,
            revision=old.revision + 1,
            source_event=old.source_event,
        )
        revised.tokens = index_tokens(revised)
        stale = old.to_dict()
        stale["superseded_by"] = revised.memory_id
        stale["updated_at"] = float(now)
        return revised, [
            LedgerOp("memory", "append", revised.memory_id, revised.to_dict()),
            LedgerOp("memory", "update", old.memory_id, {"superseded_by": revised.memory_id, "updated_at": float(now)}),
        ]

    def write(self, item: MemoryItem) -> str:
        """Removed on purpose: writing memory outside a transition would bypass the log."""
        raise KernelError(
            "memory writes go through the kernel transition; use kernel.remember() "
            "or LifeHistoryStore.stage() inside a mutator"
        )

    # -- contradiction ------------------------------------------------------
    def contradictions(self, candidate: MemoryItem, limit: int = 8) -> List[Dict[str, Any]]:
        """Live memories asserting a different value for the same claim about the same subject."""
        claims = candidate.claims()
        if not claims:
            return []
        subject = candidate.subject
        found: List[Dict[str, Any]] = []
        for other in self.items:
            if other.memory_id == candidate.memory_id or not other.live or other.subject != subject:
                continue
            if other.trust < candidate.trust:
                continue  # a weaker memory does not contradict a stronger one
            other_claims = other.claims()
            for key, value in claims.items():
                if key in other_claims and other_claims[key] != value:
                    found.append(
                        {
                            "memory_id": other.memory_id,
                            "claim": key,
                            "mine": value,
                            "theirs": other.claims()[key],
                            "trust": other.trust,
                        }
                    )
                    break
            if len(found) >= limit:
                break
        return found

    def best_belief(self, subject: str, claim: str) -> Optional[MemoryItem]:
        """The live memory with the highest trust that asserts ``claim`` about ``subject``."""
        best: Optional[MemoryItem] = None
        for item in self.items:
            trusted_more = best is None or (item.trust, item.created_at) > (best.trust, best.created_at)
            if item.live and item.subject == subject and claim in item.claims() and trusted_more:
                best = item
        return best

    # -- recall -------------------------------------------------------------
    def _idf(self, tokens: Sequence[str]) -> Dict[str, float]:
        items = self.items
        total = max(len(items), 1)
        live_tokens = [set(item.tokens) | set(tokenize(item.text)) for item in items if item.live]
        weight: Dict[str, float] = {}
        for token in set(tokens):
            df = sum(1 for owned in live_tokens if token in owned)
            weight[token] = math.log(1.0 + (total - df + 0.5) / (df + 0.5))
        return weight

    def score(
        self,
        item: MemoryItem,
        tokens: Sequence[str],
        idf: Dict[str, float],
        now: Optional[float] = None,
        weights: Optional[Dict[str, float]] = None,
    ) -> float:
        """Recall score in [0, 1]: lexical match, salience, importance, trust and freshness.

        ``weights`` may override ``lexical``/``salience``/``importance``/``trust``
        (an evolvable strategy parameter); they are re-normalized to sum to one.
        """
        w = {"lexical": 0.55, "salience": 0.15, "importance": 0.15, "trust": 0.15}
        w.update({k: float(v) for k, v in (weights or {}).items() if k in w})
        total = sum(w.values()) or 1.0
        w = {k: v / total for k, v in w.items()}
        owned = set(item.tokens) | set(tokenize(item.text))
        lexical = 0.0
        ceiling = 0.0
        for token in set(tokens):
            weight = idf.get(token, 0.0)
            ceiling += weight
            if token in owned:
                lexical += weight
        lexical = lexical / ceiling if ceiling else 0.0
        recency = 1.0
        if now is not None and item.last_accessed:
            recency = 1.0 / (1.0 + math.log1p(max(now - item.last_accessed, 0.0) / 3600.0))
        return round(
            w["lexical"] * lexical
            + w["salience"] * item.salience
            + w["importance"] * item.importance
            + w["trust"] * item.trust * recency,
            6,
        )

    def recall(
        self,
        query: str = "",
        kind: Optional[MemoryKind] = None,
        limit: int = 10,
        now: Optional[float] = None,
        include_superseded: bool = False,
        weights: Optional[Dict[str, float]] = None,
    ) -> List[MemoryItem]:
        """Return the best matching live memories, most relevant first.

        Without a query the order is salience/importance/trust (most memorable
        first); with a query it is a BM25-style lexical match blended with those.
        """
        wanted = MemoryKind(kind) if kind is not None else None
        candidates = [
            item for item in self.items if (wanted is None or item.kind == wanted) and (include_superseded or item.live)
        ]
        tokens = tokenize(query)
        if tokens:
            idf = self._idf(tokens)
            wanted_tokens = set(tokens)
            scored = []
            for item in candidates:
                owned = set(item.tokens) | set(tokenize(item.text))
                if not wanted_tokens & owned:
                    continue  # a query that shares no word with a memory does not recall it
                scored.append((self.score(item, tokens, idf, now, weights), item))
        else:
            scored = [(item.salience + item.importance + item.trust, item) for item in candidates]
        scored.sort(key=lambda pair: (-pair[0], -pair[1].created_at, pair[1].memory_id))
        return [item for _, item in scored[: max(int(limit), 0)]]

    def snapshot(self) -> List[Dict[str, Any]]:
        return [item.to_dict() for item in self.items]
