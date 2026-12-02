"""Transition-level invariants.

Every invariant sees four things: the ``working`` state after the mutator ran,
the ``EventRecord`` that would be committed (including the exact ``ops``), the
live state the transition started from, and the ``TransitionContext``. A
violation raises ``TransitionRejected`` *before* anything is written, so the
live state, the log and the projections are never left half-applied.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, NoReturn, Optional, Protocol, Sequence

from laap_kernel.agi.errors import TransitionRejected
from laap_kernel.agi.kernel.contracts import TransitionContext
from laap_kernel.agi.kernel.events import EventRecord, EventType
from laap_kernel.agi.kernel.ops import Op
from laap_kernel.agi.kernel.state import CognitiveState

__all__ = [
    "AuthorizationInvariant",
    "EventAppendInvariant",
    "GoalInvariant",
    "IdentityInvariant",
    "Invariant",
    "InvariantResult",
    "InvariantSet",
    "SafetyInvariant",
    "TransitionInvariant",
]

#: Top-level fields that no ordinary transition may touch.
ROOT_PROTECTED = frozenset({"agent_id", "created_at", "continuity_epoch"})
#: Identity keys that stay fixed for the whole life of one agent instance.
IDENTITY_PROTECTED = frozenset({"agent_id", "origin", "created_at", "immutable_facts"})
#: Events whose transition needs the owner's authorization.
OWNER_EVENTS = frozenset({EventType.POLICY_CHANGE, EventType.MODEL_SWITCH, EventType.EVOLUTION})
#: Transitions that may create, issue, refuse or consume a confirmation.
CONFIRMATION_EVENTS = frozenset(
    {EventType.GENESIS, EventType.CONFIRM, EventType.GOVERNANCE_BLOCK, EventType.ACT, EventType.RECOVERY}
)
LIFECYCLE_STATES = frozenset({"booting", "awake", "drowsy", "asleep", "hibernating", "recovering", "terminated"})


class TransitionInvariant(Protocol):
    name: str

    def check(
        self,
        working: CognitiveState,
        record: EventRecord,
        live: CognitiveState,
        context: TransitionContext,
    ) -> None:
        """Raise ``TransitionRejected`` when the transition must not be committed."""
        raise NotImplementedError


class Invariant:
    """Base class giving every invariant a stable ``name`` and a ``reject`` helper."""

    name = "invariant"

    def reject(self, reason: str) -> NoReturn:
        raise TransitionRejected([f"{self.name}: {reason}"])

    def check(
        self,
        working: CognitiveState,
        record: EventRecord,
        live: CognitiveState,
        context: TransitionContext,
    ) -> None:
        raise NotImplementedError


@dataclass
class InvariantResult:
    passed: bool
    violations: List[str] = field(default_factory=list)


def _touched(ops: Sequence[Op], root: str, child: Optional[str] = None) -> bool:
    """True when any operation writes below ``root`` (or ``root.child``)."""
    for op in ops:
        path = op.get("path") or []
        if not path or path[0] != root:
            continue
        if child is None or (len(path) > 1 and path[1] == child):
            return True
    return False


class IdentityInvariant(Invariant):
    """Agent id, origin, creation time and immutable facts can never change."""

    name = "identity"

    def check(
        self, working: CognitiveState, record: EventRecord, live: CognitiveState, context: TransitionContext
    ) -> None:
        etype = record.event.type
        if working.agent_id != live.agent_id or working.created_at != live.created_at:
            self.reject("agent identity drifted without an identity op")
        live_facts = live.identity.get("immutable_facts") or {}
        for op in record.ops:
            path = op.get("path") or []
            if not path:
                self.reject("replacing the whole state is not allowed")
            root = path[0]
            if root in ROOT_PROTECTED:
                allowed = etype is EventType.GENESIS or (root == "continuity_epoch" and etype is EventType.RECOVERY)
                if not allowed:
                    self.reject(f"{root} is immutable")
            if root == "values" and etype is not EventType.IDENTITY_UPDATE:
                self.reject("values may only change via identity_update")
            if root != "identity":
                continue
            if etype is EventType.GENESIS:
                continue  # genesis writes the initial facts wholesale
            if etype is not EventType.IDENTITY_UPDATE:
                self.reject(f"identity may only change via identity events, got {etype.value}")
            if path[1:] == ["name"] and op.get("op") == "set":
                continue
            if len(path) == 3 and path[1] == "immutable_facts":
                if op.get("op") == "delete":
                    self.reject("immutable facts cannot be removed")
                if path[2] in live_facts:
                    self.reject(f"immutable fact {path[2]!r} already exists and cannot change")
                continue
            self.reject(f"identity path {'/'.join(str(p) for p in path[1:])} is not changeable")


class AuthorizationInvariant(Invariant):
    """Kernel-level changes (policy, model, identity, self-modification) need the owner."""

    name = "authorization"

    def check(
        self, working: CognitiveState, record: EventRecord, live: CognitiveState, context: TransitionContext
    ) -> None:
        etype = record.event.type
        if (etype in OWNER_EVENTS or etype is EventType.IDENTITY_UPDATE) and context.authorization != "owner":
            self.reject(f"{etype.value} requires owner authorization")
        if _touched(record.ops, "governance", "policy") and etype not in (
            EventType.POLICY_CHANGE,
            EventType.GENESIS,
        ):
            self.reject("policy may only change via policy_change")
        if _touched(record.ops, "governance", "confirmations") and etype not in CONFIRMATION_EVENTS:
            self.reject("confirmations are issued by confirm events and consumed by the acting transition")
        # Only a committed, owner-authorized evolution event may change what the kernel learned
        # about itself. Genesis creates these sections; a schema migration may only add the
        # ones an older log never had.
        if etype not in (EventType.GENESIS, EventType.MIGRATE):
            for section in ("skills", "strategy_params", "evolution"):
                if _touched(record.ops, "meta_state", section) and etype is not EventType.EVOLUTION:
                    self.reject(f"meta_state.{section} may only change via an evolution event")


class SafetyInvariant(Invariant):
    """Control variables stay finite and within their physical bounds."""

    name = "safety"

    def check(
        self, working: CognitiveState, record: EventRecord, live: CognitiveState, context: TransitionContext
    ) -> None:
        for key, value in working.vector.to_dict().items():
            if not 0.0 <= value <= 1.0:
                self.reject(f"vector.{key}={value} outside [0, 1]")
        if working.lifecycle not in LIFECYCLE_STATES:
            self.reject(f"unknown lifecycle state {working.lifecycle!r}")
        for goal_id, goal in working.goals.items():
            for bound in ("priority", "progress", "urgency"):
                if bound in goal and not 0.0 <= float(goal[bound]) <= 1.0:
                    self.reject(f"goal {goal_id} {bound} outside [0, 1]")


class GoalInvariant(Invariant):
    """The active goal must exist, and exploration (L2) never outranks maintenance (L0)."""

    name = "goal"

    def check(
        self, working: CognitiveState, record: EventRecord, live: CognitiveState, context: TransitionContext
    ) -> None:
        if not working.active_goal_id:
            return
        goal = working.goals.get(working.active_goal_id)
        if goal is None:
            self.reject(f"active goal {working.active_goal_id} does not exist")
        if goal.get("status") in ("completed", "dropped"):
            self.reject(f"active goal {working.active_goal_id} is {goal.get('status')}")
        if int(goal.get("layer", 1)) == 2:
            for other_id, other in working.goals.items():
                if int(other.get("layer", 1)) == 0 and other.get("blocking"):
                    self.reject(
                        f"exploratory goal {working.active_goal_id} cannot bypass blocking maintenance goal {other_id}"
                    )


class EventAppendInvariant:
    """The chain has no gaps: sequence numbers are contiguous and each record starts where the last one ended.

    Not a transition invariant: it is checked by the event store on the finished
    record (after ``seq`` and hashes are assigned) and again for every record
    during replay.
    """

    name = "event_append"

    @staticmethod
    def check_record(record: EventRecord, previous: Optional[EventRecord]) -> None:
        if previous is None:
            if record.seq != 1:
                raise TransitionRejected([f"event_append: first record must have seq 1, got {record.seq}"])
            return
        if record.seq != previous.seq + 1:
            raise TransitionRejected([f"event_append: seq {record.seq} does not follow {previous.seq}"])
        if record.state_before != previous.state_after:
            raise TransitionRejected(["event_append: state_before does not match the previous record's state_after"])
        if record.prev_hash != previous.record_hash:
            raise TransitionRejected([f"event_append: record {record.seq} is not chained to its predecessor"])


def default_invariants() -> List[TransitionInvariant]:
    return [IdentityInvariant(), AuthorizationInvariant(), SafetyInvariant(), GoalInvariant()]


class InvariantSet:
    def __init__(self, invariants: Optional[Sequence[TransitionInvariant]] = None) -> None:
        self._invariants: List[TransitionInvariant] = (
            list(invariants) if invariants is not None else default_invariants()
        )

    @property
    def invariants(self) -> List[TransitionInvariant]:
        return list(self._invariants)

    def check(
        self,
        working: CognitiveState,
        record: EventRecord,
        live: CognitiveState,
        context: TransitionContext,
    ) -> None:
        for invariant in self._invariants:
            invariant.check(working, record, live, context)

    def evaluate(
        self,
        working: CognitiveState,
        record: EventRecord,
        live: CognitiveState,
        context: TransitionContext,
    ) -> InvariantResult:
        """Like :meth:`check` but collects every violation instead of raising."""
        violations: List[str] = []
        for invariant in self._invariants:
            try:
                invariant.check(working, record, live, context)
            except TransitionRejected as exc:
                violations.extend(exc.reasons)
        return InvariantResult(passed=not violations, violations=violations)
