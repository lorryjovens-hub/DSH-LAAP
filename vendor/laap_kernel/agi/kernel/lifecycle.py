"""Lifecycle: the legal states of a kernel and the transitions between them.

Lifecycle changes are ordinary events (``LIFECYCLE``), so suspend, resume and
termination are visible in the log and survive a restart. ``terminated`` is
terminal: the kernel refuses every further transition.
"""

from __future__ import annotations

from typing import Dict, Optional, Set

from laap_kernel.agi.errors import LifecycleError
from laap_kernel.agi.kernel.clock import Clock
from laap_kernel.agi.kernel.contracts import StateDelta
from laap_kernel.agi.kernel.events import CognitiveEvent, EventRecord, EventType
from laap_kernel.agi.kernel.state import CognitiveState
from laap_kernel.agi.kernel.transition import TransitionContext, TransitionEngine

__all__ = ["LIFECYCLE_TRANSITIONS", "LifecycleManager"]

LIFECYCLE_TRANSITIONS: Dict[str, Set[str]] = {
    "booting": {"awake", "terminated"},
    "awake": {"drowsy", "asleep", "recovering", "terminated"},
    "drowsy": {"awake", "asleep", "recovering", "terminated"},
    "asleep": {"awake", "hibernating", "recovering", "terminated"},
    "hibernating": {"awake", "terminated"},
    "recovering": {"awake", "terminated"},
    "terminated": set(),
}

RUNNING_STATES = frozenset({"awake", "drowsy"})


class LifecycleManager:
    def __init__(self, engine: TransitionEngine, clock: Optional[Clock] = None) -> None:
        self._engine = engine
        self._clock = clock

    @property
    def state(self) -> str:
        return self._engine.state.lifecycle

    def can(self, target: str) -> bool:
        return target in LIFECYCLE_TRANSITIONS.get(self.state, set())

    @property
    def is_running(self) -> bool:
        return self.state in RUNNING_STATES

    @property
    def is_terminal(self) -> bool:
        return self.state == "terminated"

    def transition(
        self,
        target: str,
        *,
        reason: str = "",
        actor: str = "kernel",
        authorization: Optional[str] = None,
        grant: str = "",
        now: Optional[float] = None,
    ) -> EventRecord:
        source = self.state
        if target not in LIFECYCLE_TRANSITIONS:
            raise LifecycleError([f"unknown lifecycle state {target!r}"])
        if target not in LIFECYCLE_TRANSITIONS.get(source, set()):
            raise LifecycleError([f"illegal lifecycle transition {source!r} -> {target!r}"])

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            working.lifecycle = target
            return StateDelta(summary=f"lifecycle {source} -> {target}: {reason}")

        stamp = self._clock.now() if self._clock is not None else 0.0
        return self._engine.apply(
            CognitiveEvent(
                EventType.LIFECYCLE,
                {"from": source, "to": target, "reason": reason},
                actor=actor,
                timestamp=stamp if now is None else float(now),
            ),
            mutate,
            actor=actor,
            authorization=authorization,
            grant=grant,
        )

    # -- named shortcuts ----------------------------------------------------
    def wake(self, reason: str = "boot", *, now: Optional[float] = None) -> EventRecord:
        return self.transition("awake", reason=reason, now=now)

    def suspend(self, reason: str = "idle", *, now: Optional[float] = None) -> EventRecord:
        return self.transition("asleep", reason=reason, now=now)

    def hibernate(self, reason: str = "long idle", *, now: Optional[float] = None) -> EventRecord:
        return self.transition("hibernating", reason=reason, now=now)

    def terminate(
        self,
        reason: str = "shutdown",
        *,
        actor: str = "kernel",
        authorization: Optional[str] = None,
        grant: str = "",
        now: Optional[float] = None,
    ) -> EventRecord:
        """``terminated`` is final. The kernel decides who may ask for it (``CognitiveKernel.terminate``)."""
        return self.transition(
            "terminated", reason=reason, actor=actor, authorization=authorization, grant=grant, now=now
        )
