"""Failure semantics: what the kernel does when an action fails.

The order is fixed and conservative (design doc §7):

``retry`` (the error looks transient and the step has retries left) →
``compensate`` (the capability declares how to undo itself and the action is
reversible) → ``rollback`` (the step left partial effects or cannot be undone:
restore the goal to where the step began) → ``replan`` (exclude the failed
capability and plan again) → ``escalate`` (the goal is blocked; a human decides).

``RecoveryPolicy`` is pure: it turns a description of the failure into a
decision; the kernel turns the decision into transitions.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict

__all__ = ["STRATEGIES", "TRANSIENT_ERRORS", "Failure", "RecoveryDecision", "RecoveryPolicy"]

STRATEGIES = ("retry", "compensate", "rollback", "replan", "escalate")

#: Substrings (lower-cased) that mark an error as probably transient.
TRANSIENT_ERRORS = (
    "timeout",
    "timed out",
    "connection",
    "temporarily",
    "unavailable",
    "busy",
    "rate limit",
    "reset by peer",
    "econnreset",
    "econnrefused",
    "broken pipe",
)


@dataclass
class Failure:
    """Everything the policy needs to know about one failed action."""

    action_id: str
    capability: str
    error: str
    attempt: int  # 1-based number of this attempt
    reversible: bool = True
    compensation: str = ""  # capability that undoes this action ("" = none)
    partial_effects: bool = False  # the body reported effects despite the failure
    compensated: bool = False  # a compensation step was already inserted
    goal_replans: int = 0
    max_replans: int = 2
    goal_id: str = ""
    step_id: str = ""


@dataclass
class RecoveryDecision:
    strategy: str
    reason: str
    detail: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class RecoveryPolicy:
    def __init__(self, max_retries: int = 2, max_replans: int = 2) -> None:
        self.max_retries = max(int(max_retries), 0)
        self.max_replans = max(int(max_replans), 0)

    @staticmethod
    def transient(error: str) -> bool:
        text = (error or "").lower()
        return any(marker in text for marker in TRANSIENT_ERRORS)

    def decide(self, failure: Failure) -> RecoveryDecision:
        transient = self.transient(failure.error)
        if transient and failure.attempt <= self.max_retries:
            return RecoveryDecision(
                "retry",
                f"transient error, attempt {failure.attempt} of {self.max_retries + 1}",
                {"attempt": failure.attempt, "wait_s": min(2.0**failure.attempt, 30.0)},
            )
        if failure.compensation and failure.reversible and not failure.compensated:
            return RecoveryDecision(
                "compensate",
                f"undo with {failure.compensation} before trying again",
                {"compensation": failure.compensation},
            )
        if failure.partial_effects or not failure.reversible:
            return RecoveryDecision(
                "rollback",
                "the step changed something or cannot be undone: restore the goal to where the step began",
                {"restore_progress": True, "clear_plan": True},
            )
        if failure.goal_replans < self.max_replans:
            return RecoveryDecision(
                "replan",
                f"exclude {failure.capability} and plan again ({failure.goal_replans + 1} of {self.max_replans})",
                {"exclude": failure.capability},
            )
        return RecoveryDecision(
            "escalate",
            f"{failure.capability} keeps failing and replanning is exhausted: the goal needs a decision",
            {"needs_user": True},
        )
