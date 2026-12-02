"""Identity gate.

The kernel owns canonical identity (``state.identity``). ``IdentityLedger`` is
the gate through which identity facts are read and the *only* way they change:

* ``agent_id``, ``origin`` and ``created_at`` form the **identity root**. It is
  fixed at genesis and its hash is the fingerprint that survives restarts,
  model swaps and context wipes.
* ``name``, ``immutable_facts`` (additions only) and ``values`` change only via
  an ``IDENTITY_UPDATE`` transition that carries owner authorization.

Nothing here writes to the state directly; every change is a transition, and
the ``IdentityInvariant`` would reject a bypass even if something tried.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from laap_kernel.agi.common import canonical_json, sha256_text
from laap_kernel.agi.errors import IdentityConflictError
from laap_kernel.agi.kernel.contracts import StateDelta
from laap_kernel.agi.kernel.events import CognitiveEvent, EventRecord, EventType
from laap_kernel.agi.kernel.projections import LedgerOp
from laap_kernel.agi.kernel.state import CognitiveState
from laap_kernel.agi.kernel.transition import TransitionContext, TransitionEngine

__all__ = ["IdentityLedger", "identity_root"]

ROOT_KEYS = ("agent_id", "origin", "created_at")


def identity_root(identity: Dict[str, Any]) -> Dict[str, Any]:
    """The part of identity that can never change for one agent instance."""
    return {
        "agent_id": str(identity.get("agent_id", "")),
        "origin": str(identity.get("origin", "laap")),
        "created_at": float(identity.get("created_at", 0.0)),
    }


class IdentityLedger:
    def __init__(
        self,
        agent_id: str,
        name: str,
        origin: str = "laap",
        created_at: Optional[float] = None,
        immutable_facts: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.agent_id = agent_id
        self.name = name
        self.origin = origin
        self._created_at = created_at
        self._facts = dict(immutable_facts or {})
        self._engine: Optional[TransitionEngine] = None

    # -- wiring -------------------------------------------------------------
    def bind(self, engine: TransitionEngine) -> None:
        self._engine = engine

    @property
    def engine(self) -> TransitionEngine:
        if self._engine is None:
            raise IdentityConflictError("identity ledger is not bound to a kernel")
        return self._engine

    def facts(self) -> Dict[str, Any]:
        """Identity as stored in the kernel state (falls back to constructor values)."""
        if self._engine is None:
            return {
                "agent_id": self.agent_id,
                "name": self.name,
                "origin": self.origin,
                "created_at": self._created_at,
                "immutable_facts": dict(self._facts),
            }
        return self._engine.state.identity

    # -- compat attributes (read from the kernel state) ---------------------
    @property
    def created_at(self) -> float:
        return float(self.facts().get("created_at", self._created_at or 0.0))

    @property
    def immutable_facts(self) -> Dict[str, Any]:
        return self.facts().setdefault("immutable_facts", {})

    @property
    def continuity_epoch(self) -> int:
        return int(self._engine.state.continuity_epoch) if self._engine else 0

    # -- fingerprint --------------------------------------------------------
    def fingerprint(self) -> str:
        """Hash of the identity root; stable for the whole life of the instance."""
        return sha256_text(canonical_json(identity_root(self.facts())))

    def verify(self, fingerprint: str) -> bool:
        return self.fingerprint() == fingerprint

    def assert_consistent(self, agent_id: Optional[str] = None, name: Optional[str] = None) -> None:
        """Refuse to continue a log that belongs to somebody else."""
        stored = self.facts()
        if agent_id is not None and str(stored.get("agent_id")) != str(agent_id):
            raise IdentityConflictError(
                f"state directory belongs to agent {stored.get('agent_id')!r}, not {agent_id!r}"
            )
        if name is not None and stored.get("name") and str(stored.get("name")) != str(name):
            raise IdentityConflictError(f"state directory belongs to {stored.get('name')!r}, not {name!r}")

    # -- owner-only changes -------------------------------------------------
    def _identity_update(
        self,
        payload: Dict[str, Any],
        mutate_body: Callable[[CognitiveState], None],
        *,
        grant: str,
        actor: str = "owner",
        now: float,
        summary: str,
    ) -> EventRecord:
        event = CognitiveEvent(EventType.IDENTITY_UPDATE, payload, actor=actor, timestamp=now)

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            mutate_body(working)
            return StateDelta(
                summary=summary,
                writes=[
                    LedgerOp(
                        "lineage",
                        "append",
                        event.event_id,
                        {
                            "event_id": event.event_id,
                            "type": EventType.IDENTITY_UPDATE.value,
                            "at": context.now,
                            "summary": summary,
                            "fingerprint": sha256_text(canonical_json(identity_root(working.identity))),
                        },
                    )
                ],
            )

        return self.engine.apply(event, mutate, actor=actor, authorization="owner", grant=grant)

    def update_name(self, new_name: str, *, grant: str, now: float, reason: str = "") -> EventRecord:
        if not isinstance(new_name, str):
            raise IdentityConflictError(f"a name must be a string, not {type(new_name).__name__}")
        new_name = new_name.strip()
        if not new_name:
            raise IdentityConflictError("name must not be empty")

        def body(working: CognitiveState) -> None:
            working.identity["name"] = new_name

        return self._identity_update(
            {"name": new_name, "reason": reason}, body, grant=grant, now=now, summary=f"renamed to {new_name!r}"
        )

    def add_immutable_fact(self, key: str, value: Any, *, grant: str, now: float, reason: str = "") -> EventRecord:
        """Add one immutable fact. Existing facts can never be changed or removed."""
        existing = self.immutable_facts
        if key in existing:
            raise IdentityConflictError(f"immutable fact {key!r} already exists")

        def body(working: CognitiveState) -> None:
            facts = working.identity.setdefault("immutable_facts", {})
            facts[key] = value  # may only add; the invariant refuses changes to the root keys

        return self._identity_update(
            {"fact": key, "reason": reason}, body, grant=grant, now=now, summary=f"immutable fact {key!r} added"
        )

    def set_values(self, values: Dict[str, float], *, grant: str, now: float, reason: str = "") -> EventRecord:
        """Replace the value weights used in goal arbitration (owner only)."""
        if not values:
            raise IdentityConflictError("values must be a non-empty mapping of weights, each weight in [0, 1]")
        for name, weight in values.items():
            try:
                number = float(weight)
            except (TypeError, ValueError) as exc:
                raise IdentityConflictError(
                    f"value {name!r} must be a number: weight in [0, 1], not {weight!r}"
                ) from exc
            if not 0.0 <= number <= 1.0:
                raise IdentityConflictError(f"value {name!r} must be a weight in [0, 1], not {number!r}")

        def body(working: CognitiveState) -> None:
            working.values = {str(k): float(v) for k, v in values.items()}

        return self._identity_update(
            {"values": dict(values), "reason": reason}, body, grant=grant, now=now, summary="value weights changed"
        )
