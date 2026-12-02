"""Autobiographical memory: the ordered story of what happened to this agent.

Life events live in the ``life_events`` ledger. Compared with episodic memory
(the full record of experience) the autobiography is small and curated: one
entry per significant occurrence (action, goal change, governance block,
identity change, recovery), each with an ``identity_link`` saying how much the
event is *the agent's own doing*.

It answers "what happened to me, in order, and why does it matter to me", not
"what do I know" (that is memory) and not "who am I" (that is identity).
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Dict, Iterable, List, Optional, Tuple

from laap_kernel.agi.common import clamp, utc_iso
from laap_kernel.agi.errors import KernelError
from laap_kernel.agi.kernel.projections import Ledger, LedgerOp

__all__ = ["LIFE_EVENT_KINDS", "AutobiographicalMemory", "LifeEvent"]

LIFE_EVENT_KINDS = (
    "action",
    "goal",
    "plan",
    "reflection",
    "identity",
    "governance",
    "lifecycle",
    "recovery",
    "perception",
    "verification",
    "consolidation",
    "embodiment",
    "model",
    "evolution",
    "memory",
)


@dataclass
class LifeEvent:
    event_id: str
    timestamp: float
    title: str
    description: str
    kind: str = "action"
    evidence: Dict[str, Any] = field(default_factory=dict)
    goal_id: str = ""
    identity_link: float = 0.5
    causal_links: List[str] = field(default_factory=list)
    importance: float = 0.5
    source_event: str = ""
    seq: int = 0

    def __post_init__(self) -> None:
        if self.kind not in LIFE_EVENT_KINDS:
            raise ValueError(f"unknown life event kind {self.kind!r}")

    def to_dict(self) -> Dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> LifeEvent:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


class AutobiographicalMemory:
    """View over the ``life_events`` ledger."""

    def __init__(self, max_events: int = 50_000) -> None:
        self.max_events = max(int(max_events), 1)
        self._ledger: Optional[Ledger] = None

    def bind(self, ledger: Ledger) -> None:
        self._ledger = ledger

    @property
    def ledger(self) -> Ledger:
        if self._ledger is None:
            raise KernelError("autobiographical memory is not bound to a ledger")
        return self._ledger

    @property
    def events(self) -> List[LifeEvent]:
        return [item for item in self.ledger.values() if isinstance(item, LifeEvent)]

    def __len__(self) -> int:
        return len(self.events)

    def get(self, event_id: str) -> Optional[LifeEvent]:
        item = self.ledger.get(event_id)
        return item if isinstance(item, LifeEvent) else None

    def recent(self, n: int = 20) -> List[LifeEvent]:
        n = max(int(n), 0)
        return self.events[len(self.events) - n :] if n else []

    def by_goal(self, goal_id: str) -> List[LifeEvent]:
        return [event for event in self.events if event.goal_id == goal_id]

    def by_kind(self, kind: str) -> List[LifeEvent]:
        return [event for event in self.events if event.kind == kind]

    # -- staging ------------------------------------------------------------
    def stage(
        self,
        *,
        title: str,
        description: str,
        kind: str = "action",
        now: float = 0.0,
        event_id: Optional[str] = None,
        evidence: Optional[Dict[str, Any]] = None,
        goal_id: str = "",
        identity_link: float = 0.5,
        causal_links: Optional[Iterable[str]] = None,
        importance: float = 0.5,
        source_event: str = "",
    ) -> Tuple[LifeEvent, LedgerOp]:
        """Build a life event and the ledger operation that would append it."""
        event = LifeEvent(
            event_id=event_id or f"life_{len(self):010d}_{int(now * 1000) % 1_000_000:06d}",
            timestamp=float(now),
            title=str(title),
            description=str(description),
            kind=kind,
            evidence=dict(evidence or {}),
            goal_id=goal_id,
            identity_link=clamp(identity_link),
            causal_links=list(causal_links or []),
            importance=clamp(importance),
            source_event=source_event,
        )
        return event, LedgerOp("life_events", "append", event.event_id, event.to_dict())

    # -- reading ------------------------------------------------------------
    def narrative(self, limit: int = 12) -> str:
        """One line per recent event, oldest first."""
        lines = []
        for event in self.recent(limit):
            stamp = utc_iso(event.timestamp) if event.timestamp else "-"
            goal = f" [{event.goal_id}]" if event.goal_id else ""
            lines.append(f"{stamp} ({event.kind}) {event.title}{goal}: {event.description}")
        return "\n".join(lines)

    def mine_share(self, n: int = 20) -> float:
        """Mean identity link over recent events: how much of recent life was self-initiated."""
        recent = self.recent(n)
        if not recent:
            return 0.0
        return round(sum(event.identity_link for event in recent) / len(recent), 6)

    def snapshot(self) -> List[Dict[str, Any]]:
        return [event.to_dict() for event in self.events]
