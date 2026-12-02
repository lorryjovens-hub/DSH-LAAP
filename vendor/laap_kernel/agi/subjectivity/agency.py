"""Agency boundary: who initiated an action, under whose authority, and whether
its consequences were verified.

Every executed, blocked or confirmed action produces one ``AgencyRecord`` in
the ``agency`` ledger. The records make the boundary between "I decided" and
"someone decided for me" inspectable after the fact, which is what the paper
calls the agency boundary: the system can tell which part of its behaviour it
owns.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Dict, List, Optional

from laap_kernel.agi.errors import KernelError
from laap_kernel.agi.kernel.projections import Ledger, LedgerOp

__all__ = ["AgencyBoundary", "AgencyRecord"]


@dataclass
class AgencyRecord:
    action_id: str
    initiator: str  # who decided: kernel | user | system | planner | recovery
    authorization: str  # authority the action carried
    timestamp: float
    capability: str = ""
    source: str = ""  # on whose behalf: user | system | internal
    consequence_verified: bool = False
    success: Optional[bool] = None
    goal_id: str = ""
    confirmed: bool = False
    outcome: str = "executed"  # executed | blocked | pending_confirmation

    def to_dict(self) -> Dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> AgencyRecord:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


class AgencyBoundary:
    def __init__(self, max_records: int = 20_000) -> None:
        self.max_records = max(int(max_records), 1)
        self._ledger: Optional[Ledger] = None

    def bind(self, ledger: Ledger) -> None:
        self._ledger = ledger

    @property
    def ledger(self) -> Ledger:
        if self._ledger is None:
            raise KernelError("agency boundary is not bound to a ledger")
        return self._ledger

    @property
    def records(self) -> List[AgencyRecord]:
        return [item for item in self.ledger.values() if isinstance(item, AgencyRecord)]

    def __len__(self) -> int:
        return len(self.records)

    def get(self, action_id: str) -> Optional[AgencyRecord]:
        item = self.ledger.get(action_id)
        return item if isinstance(item, AgencyRecord) else None

    def recent(self, n: int = 20) -> List[AgencyRecord]:
        n = max(int(n), 0)
        return self.records[len(self.records) - n :] if n else []

    # -- staging ------------------------------------------------------------
    def stage(
        self,
        action: Any,
        *,
        initiator: str,
        authorization: str,
        source: str,
        now: float,
        outcome: str = "executed",
        confirmed: bool = False,
    ) -> AgencyRecord:
        record = AgencyRecord(
            action_id=str(getattr(action, "action_id", "")),
            initiator=initiator,
            authorization=authorization,
            timestamp=float(now),
            capability=str(getattr(action, "capability", "")),
            source=source,
            goal_id=str(getattr(action, "goal_id", "")),
            confirmed=confirmed,
            outcome=outcome,
        )
        return record

    def stage_op(self, record: AgencyRecord) -> LedgerOp:
        return LedgerOp("agency", "append", record.action_id, record.to_dict())

    def verify_op(self, action_id: str, *, success: bool) -> LedgerOp:
        """Operation that marks a consequence as verified (written by the observe transition)."""
        return LedgerOp("agency", "update", action_id, {"consequence_verified": True, "success": bool(success)})

    # -- reporting ----------------------------------------------------------
    def self_initiated_share(self, n: int = 20) -> float:
        """Share of recent actions the kernel itself initiated."""
        recent = [r for r in self.recent(n) if r.outcome == "executed"]
        if not recent:
            return 0.0
        return round(sum(1 for r in recent if r.initiator == "kernel") / len(recent), 6)

    def unverified(self) -> List[AgencyRecord]:
        return [r for r in self.records if r.outcome == "executed" and not r.consequence_verified]

    def report(self, n: int = 50) -> Dict[str, Any]:
        window = self.recent(n)
        by_level: Dict[str, int] = {}
        for record in window:
            by_level[record.authorization] = by_level.get(record.authorization, 0) + 1
        executed = [r for r in window if r.outcome == "executed"]
        return {
            "window": len(window),
            "executed": len(executed),
            "blocked": sum(1 for r in window if r.outcome == "blocked"),
            "verified": sum(1 for r in executed if r.consequence_verified),
            "self_initiated_share": self.self_initiated_share(n),
            "by_authorization": by_level,
        }
