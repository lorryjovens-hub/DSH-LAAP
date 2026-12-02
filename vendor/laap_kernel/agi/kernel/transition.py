"""The transition engine: the only way the canonical state changes.

One call to :meth:`TransitionEngine.apply` runs a mutation on a private copy of
the state, validates it, records exactly what changed as operations, commits a
single hash-chained event, and only then swaps the live state. Any failure
before the commit point leaves the kernel exactly as it was:

* the mutator raises, or produces a non-finite or non-reproducible state;
* an invariant rejects the transition;
* the durable append fails (``ContinuityError``).

Nothing is written to the log or to a ledger in any of those cases.
"""

from __future__ import annotations

import copy
import hmac
import threading
from typing import Any, Callable, Dict, List, Optional, Union

from laap_kernel.agi.errors import ContinuityError, GovernanceError, TransitionRejected
from laap_kernel.agi.kernel.contracts import (
    AUTHORIZATION_LEVELS,
    Mutator,
    StateDelta,
    TransitionContext,
)
from laap_kernel.agi.kernel.events import CognitiveEvent, EventRecord, EventType
from laap_kernel.agi.kernel.invariants import InvariantSet
from laap_kernel.agi.kernel.ops import apply_ops, diff
from laap_kernel.agi.kernel.projections import Projections
from laap_kernel.agi.kernel.state import CognitiveState

__all__ = ["StateDelta", "TransitionContext", "TransitionEngine", "reject"]

#: Actor -> authorization level it speaks for. ``owner`` is never granted to an
#: actor by name alone; it additionally requires the configured grant.
#: Highest level an actor name may claim. ``owner`` is in the table only so the
#: engine recognises the name: owner level still always requires the grant.
ACTOR_LEVELS = {"kernel": "system", "user": "user", "system": "system", "world": "none", "owner": "owner"}


def reject(reason: str) -> None:
    """Raise ``TransitionRejected``; for mutators that detect an impossible change."""
    raise TransitionRejected([reason])


class TransitionEngine:
    """Serializes, validates and commits state transitions."""

    def __init__(
        self,
        state: CognitiveState,
        invariants: Optional[InvariantSet] = None,
        *,
        owner_grant: Optional[str] = None,
        max_rejections: int = 128,
    ) -> None:
        self._state = state
        self._invariants = invariants or InvariantSet()
        self._owner_grant = owner_grant
        self._lock = threading.RLock()
        self._projections: Optional[Projections] = None
        self._store: Any = None
        self._rejections: List[Dict[str, Any]] = []
        self._max_rejections = max(int(max_rejections), 1)
        self.last_error: Optional[Dict[str, Any]] = None
        #: Optional gate the owner of the engine may install (the kernel uses it
        #: to close a terminated kernel). It sees the event, the live state and
        #: the resolved authorization level, and returns a reason to refuse.
        self.guard: Optional[Callable[[CognitiveEvent, CognitiveState, str], Optional[str]]] = None

    # -- wiring -------------------------------------------------------------
    @property
    def state(self) -> CognitiveState:
        return self._state

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    @property
    def invariants(self) -> InvariantSet:
        return self._invariants

    @property
    def owner_configured(self) -> bool:
        return bool(self._owner_grant)

    def bind(self, store: Any, projections: Optional[Projections]) -> None:
        """Attach the commit target and the ledger projections (called by the kernel)."""
        self._store = store
        self._projections = projections

    @property
    def rejections(self) -> List[Dict[str, Any]]:
        """Recent refused transitions, newest last (diagnostics only, never state)."""
        return copy.deepcopy(self._rejections)

    def _note(self, kind: str, event: CognitiveEvent, detail: str) -> None:
        self.last_error = {
            "kind": kind,
            "event": event.type.value,
            "event_id": event.event_id,
            "detail": detail,
        }
        self._rejections.append(self.last_error)
        if len(self._rejections) > self._max_rejections:
            self._rejections.pop(0)

    # -- authorization ------------------------------------------------------
    def check_owner(self, grant: str) -> bool:
        """Constant-time comparison against the configured owner grant."""
        if not self._owner_grant or not grant:
            return False
        return hmac.compare_digest(str(grant), str(self._owner_grant))

    def resolve_authorization(self, actor: str, authorization: Optional[str], grant: str) -> str:
        """Return the effective authorization level for a transition.

        An actor cannot claim more than its own level, and ``owner`` always
        requires the grant. With no grant configured the kernel is fail-closed:
        owner-level transitions are impossible.
        """
        level = authorization or ACTOR_LEVELS.get(actor, "system")
        if level not in AUTHORIZATION_LEVELS:
            raise GovernanceError([f"unknown authorization level {level!r}"])
        if level == "owner":
            if not self.check_owner(grant):
                raise GovernanceError(["owner authorization failed: missing or invalid grant"])
            return "owner"
        claimed = ACTOR_LEVELS.get(actor, "system")
        if AUTHORIZATION_LEVELS.index(level) > AUTHORIZATION_LEVELS.index(claimed):
            raise GovernanceError([f"actor {actor!r} cannot act with {level!r} authorization"])
        return level

    # -- commit -------------------------------------------------------------
    def apply(
        self,
        event: Union[CognitiveEvent, EventType, str],
        mutate: Optional[Mutator] = None,
        *,
        actor: str = "kernel",
        authorization: Optional[str] = None,
        grant: str = "",
        base: Optional[Dict[str, Any]] = None,
    ) -> EventRecord:
        """Run ``mutate`` on a copy of the state and commit the result atomically.

        ``base`` overrides the document the operations are computed against. It
        is used exactly once, by the genesis transition, so that the first
        record carries every initial fact and the log alone can rebuild a kernel.
        """
        if not isinstance(event, CognitiveEvent):
            kind = event if isinstance(event, EventType) else EventType(str(event))
            event = CognitiveEvent(type=kind, actor=actor)
        if self._store is None:
            raise ContinuityError("transition engine is not bound to an event store")
        with self._lock:
            live = self._state
            before = live.state_hash()
            level = self.resolve_authorization(actor, authorization, grant)
            if self.guard is not None:
                reason = self.guard(event, live, level)
                if reason:
                    self._note("rejected", event, reason)
                    raise TransitionRejected([reason])
            context = TransitionContext(now=event.timestamp, actor=actor, authorization=level)
            working = copy.deepcopy(live)

            # 1. Mutate the private copy.
            if mutate is not None:
                try:
                    delta = mutate(working, context) or StateDelta()
                except TransitionRejected as exc:
                    self._note("rejected", event, "; ".join(exc.reasons))
                    raise
                except (ValueError, TypeError) as exc:
                    self._note("invalid", event, f"{type(exc).__name__}: {exc}")
                    raise TransitionRejected([f"mutation: {type(exc).__name__}: {exc}"]) from exc
            else:
                delta = StateDelta()

            # 2. Normalize: clamp the vector, re-derive views, refuse non-finite input.
            try:
                working.normalize()
            except ValueError as exc:
                self._note("invalid", event, str(exc))
                raise TransitionRejected([f"safety: {exc}"]) from exc
            working.state_version = live.state_version + 1

            # 3. Compute the exact operations and prove they reproduce the new state.
            origin = base if base is not None else live.snapshot()
            ops = diff(origin, working.snapshot())
            replayed = apply_ops(origin, ops)
            if CognitiveState.from_snapshot(replayed).state_hash() != working.state_hash():
                detail = "state delta is not reproducible from its operations"
                self._note("invalid", event, detail)
                raise TransitionRejected([f"ops: {detail}"])

            record = EventRecord(
                event=event,
                ops=copy.deepcopy(ops),
                writes=[
                    {"ledger": write.ledger, "op": write.op, "key": write.key, "data": dict(write.data)}
                    for write in delta.writes
                ],
                state_delta={"summary": delta.summary, "evidence": dict(delta.evidence)},
                evidence=dict(delta.evidence),
                confidence=float(delta.confidence),
                policy_verdict=dict(delta.verdict),
                state_before=before,
                state_after=working.state_hash(),
            )

            # 4. Invariants run before anything is written.
            try:
                self._invariants.check(working, record, live, context)
            except TransitionRejected as exc:
                self._note("rejected", event, "; ".join(exc.reasons))
                raise

            # 4b. Ledger writes must be applicable, or the post-commit step would fail.
            if delta.writes:
                if self._projections is None:
                    raise TransitionRejected(["writes: no projections are bound to this kernel"])
                problem = self._projections.validate(delta.writes)
                if problem:
                    self._note("invalid", event, problem)
                    raise TransitionRejected([f"writes: {problem}"])

            # 4c. The log must continue exactly where the live state stands.
            last = self._store.last()
            if last is None:
                if event.type is not EventType.GENESIS:
                    raise ContinuityError("the first event of a kernel must be genesis")
            elif last.state_after != before:
                raise ContinuityError("in-memory state diverges from the last committed record")

            # 5. Commit: the durable append is the single point of no return.
            self._store.append(record)  # ContinuityError -> live state untouched
            # 6. Publish: update the live object in place so external references stay valid.
            live.__dict__.update(working.__dict__)
            live.last_event_id = record.event.event_id

            # 7. Apply ledger writes only now that the event is durable.
            if delta.writes:
                assert self._projections is not None  # checked with the writes in step 4
                self._projections.apply(delta.writes)
            self.last_error = None
            return record

    # -- inspection --------------------------------------------------------
    def transition_count(self) -> int:
        return max(int(self._state.state_version), 0)
