"""SafetyKernel: the governance facade the kernel talks to.

``evaluate`` is read-only and may be called freely. Every method that changes
something takes the working state and must run inside a transition, so
governance facts (budget, confirmations, blocked history, usage counters) are
part of the replayed event log like everything else.
"""

from __future__ import annotations

import uuid
from typing import Any, Callable, Dict, Optional, Tuple

from laap_kernel.agi.common import clamp
from laap_kernel.agi.errors import ConfigError, ContinuityError, GovernanceError
from laap_kernel.agi.kernel.contracts import StateDelta
from laap_kernel.agi.kernel.events import CognitiveEvent, EventRecord, EventType
from laap_kernel.agi.kernel.state import CognitiveState
from laap_kernel.agi.kernel.transition import TransitionContext, TransitionEngine

from .permissions import (
    DecisionPolicy,
    KernelPolicy,
    PolicyDecision,
    args_digest,
    authorization_for,
    level_rank,
)

__all__ = ["SafetyKernel"]

MODE_PRUDENT = "prudent"
MODE_NORMAL = "normal"


def _governance(state: CognitiveState) -> Dict[str, Any]:
    """Return the governance section with every container present."""
    gov = state.governance
    gov.setdefault("policy", {})
    gov.setdefault("mode", MODE_NORMAL)
    gov.setdefault("pending", {})
    gov.setdefault("confirmations", {})
    gov.setdefault("blocked", [])
    gov.setdefault("usage", {})
    gov.setdefault("counts", {"allowed": 0, "blocked": 0, "charged": 0.0, "confirmed": 0})
    return gov


class SafetyKernel:
    def __init__(self, policy: Optional[KernelPolicy] = None, decision: Optional[DecisionPolicy] = None) -> None:
        self._policy = policy or KernelPolicy()
        self.decision = decision or DecisionPolicy()

    # -- policy -------------------------------------------------------------
    @property
    def policy(self) -> KernelPolicy:
        return self._policy

    def seed(self, state: CognitiveState) -> None:
        """Write the initial policy -- and every governance container -- into a fresh state (genesis only).

        Creating the whole schema here matters: a later read of the live state
        (for example ``adopt`` at boot) must never have to fill in a missing key,
        because that would change the state outside a transition.
        """
        gov = _governance(state)
        gov["policy"] = self._policy.to_dict()

    def adopt(self, state: CognitiveState) -> KernelPolicy:
        """Take the policy from the state: the log, not this object, is authoritative."""
        stored = state.governance.get("policy") or {}
        self._policy = KernelPolicy.from_dict(stored) if stored else self._policy
        if not stored:
            raise ContinuityError("the log carries no kernel policy: the state was not created by a genesis transition")
        return self._policy

    def change_policy(
        self,
        engine: TransitionEngine,
        changes: Dict[str, Any],
        *,
        now: float,
        actor: str = "owner",
        grant: str = "",
        reason: str = "",
    ) -> Tuple[KernelPolicy, EventRecord]:
        """Owner-only policy change; recorded as ``POLICY_CHANGE``."""
        updated = self._policy.replace(**changes)  # validates every field

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            _governance(working)["policy"] = updated.to_dict()
            return StateDelta(summary=f"policy change: {reason or ', '.join(sorted(changes))}")

        record = engine.apply(
            CognitiveEvent(
                EventType.POLICY_CHANGE, {"changes": dict(changes), "reason": reason}, actor=actor, timestamp=now
            ),
            mutate,
            actor=actor,
            authorization="owner",
            grant=grant,
        )
        self._policy = updated
        return updated, record

    # -- read-only evaluation ----------------------------------------------
    def evaluate(
        self,
        state: CognitiveState,
        action: Any,
        capability: Optional[Any],
        *,
        authorization: Optional[str] = None,
        now: float = 0.0,
        goal_source: str = "system",
        goal_layer: Optional[int] = None,
        expected_success: Optional[float] = None,
    ) -> PolicyDecision:
        """Decide whether ``action`` may run right now. Never mutates the state.

        ``authorization`` is what this action holds. When the caller does not
        pass it, it is the lower of the level declared on the action and the
        level its origin allows (design doc §5).
        """
        declared = str(getattr(action, "authorization", "") or "system")
        source = getattr(action, "source", "") or goal_source
        allowed_by_origin = authorization_for(goal_source if getattr(action, "goal_id", "") else source, self._policy)
        level = authorization or (
            declared if level_rank(declared) < level_rank(allowed_by_origin) else allowed_by_origin
        )
        return self.decision.evaluate(
            state,
            action,
            capability,
            authorization=level,
            policy=self._policy,
            now=now,
            goal_source=goal_source,
            goal_layer=goal_layer,
            expected_success=expected_success,
        )

    def mode_for(self, state: CognitiveState) -> str:
        return MODE_PRUDENT if state.vector.safety_budget < self._policy.prudent_threshold else MODE_NORMAL

    def effective_threshold(self, state: CognitiveState) -> float:
        return self.decision.effective_threshold(state, self._policy)

    # -- writes (each must run inside a transition) -------------------------
    def register_block(
        self, state: CognitiveState, action: Any, decision: PolicyDecision, now: float
    ) -> Dict[str, Any]:
        """Record a refused action; register it as pending when a confirmation would unblock it."""
        gov = _governance(state)
        entry = {
            "action_id": getattr(action, "action_id", ""),
            "capability": getattr(action, "capability", ""),
            "rule": decision.rule,
            "reasons": list(decision.reasons),
            "risk": decision.risk,
            "at": float(now),
            "needs_confirmation": decision.needs_confirmation,
        }
        gov["blocked"].append(entry)
        overflow = len(gov["blocked"]) - self._policy.max_blocked_history
        if overflow > 0:
            del gov["blocked"][:overflow]
        gov["counts"]["blocked"] = int(gov["counts"].get("blocked", 0)) + 1
        if decision.needs_confirmation and entry["action_id"]:
            gov["pending"][entry["action_id"]] = {
                "capability": entry["capability"],
                "arguments": dict(getattr(action, "arguments", {}) or {}),
                "goal_id": getattr(action, "goal_id", ""),
                "required": decision.required_authorization,
                "at": entry["at"],
                "rule": decision.rule,
            }
        return entry

    def clear_pending(self, state: CognitiveState, action_id: str) -> None:
        _governance(state)["pending"].pop(action_id, None)

    def register_allowed(self, state: CognitiveState) -> None:
        gov = _governance(state)
        gov["counts"]["allowed"] = int(gov["counts"].get("allowed", 0)) + 1

    def record_usage(self, state: CognitiveState, capability: str, now: float) -> None:
        gov = _governance(state)
        stamps = gov["usage"].setdefault(capability, [])
        stamps.append(float(now))
        gov["usage"][capability] = stamps[-self.decision.max_usage_window :]

    def issue_confirmation(
        self,
        engine: TransitionEngine,
        *,
        now: float,
        action_id: str = "",
        capability: str = "",
        arguments: Optional[Dict[str, Any]] = None,
        actor: str = "user",
        authorization: Optional[str] = None,
        grant: str = "",
        ttl_s: Optional[float] = None,
        comment: str = "",
        extra_mutate: Optional[Callable[[CognitiveState, str], None]] = None,
    ) -> str:
        """Approve one specific action and return a single-use confirmation token.

        The approver's level is whatever the transition engine grants to
        ``actor``; an owner must present the grant. The approval must reach at
        least the level the pending action requires (kernel-modifying
        capabilities require the owner). ``extra_mutate(working, token)`` runs
        inside the same transition and may write the token wherever the caller
        keeps it (the kernel puts it on the goal's step).
        """
        state = engine.state
        pending = _governance(state)["pending"].get(action_id) if action_id else None
        if action_id and pending is None:
            raise GovernanceError([f"no pending action {action_id!r} awaiting confirmation"])
        name = capability or (pending or {}).get("capability", "")
        args = dict(arguments if arguments is not None else (pending or {}).get("arguments", {}))
        if not name:
            raise GovernanceError(["confirmation needs a capability"])
        required = str((pending or {}).get("required") or "user")
        ttl = float(ttl_s if ttl_s is not None else self._policy.confirmation_ttl_s)
        if ttl <= 0:
            raise ConfigError("confirmation ttl must be positive")
        token = f"cfm_{uuid.uuid4().hex[:16]}"
        digest = args_digest(name, args)

        # Resolve the approver's level before anything is built so that an
        # unauthorized approval never reaches the log.
        level = engine.resolve_authorization(actor, authorization, grant)
        if level_rank(level) < level_rank(required):
            raise GovernanceError([f"{name} needs approval at {required} level or higher, {actor!r} holds {level}"])

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            gov = _governance(working)
            gov["confirmations"][token] = {
                "capability": name,
                "args_digest": digest,
                "approved_by": context.authorization,
                "approver": context.actor,
                "issued_at": context.now,
                "ttl_s": ttl,
                "used": False,
                "comment": comment,
                "action_id": action_id,
            }
            gov["counts"]["confirmed"] = int(gov["counts"].get("confirmed", 0)) + 1
            if action_id:
                gov["pending"].pop(action_id, None)
            if extra_mutate is not None:
                extra_mutate(working, token)
            return StateDelta(summary=f"confirmation issued for {name}")

        engine.apply(
            CognitiveEvent(EventType.CONFIRM, {"token": token, "capability": name}, actor=actor, timestamp=now),
            mutate,
            actor=actor,
            authorization=level,
            grant=grant,
        )
        return token

    def consume(self, state: CognitiveState, token: str) -> bool:
        """Mark a confirmation token as used (single use)."""
        record = _governance(state)["confirmations"].get(token)
        if not record or record.get("used"):
            return False  # a token is single-use: consuming it twice is not a second success
        record["used"] = True
        return True

    def charge(self, state: CognitiveState, decision: PolicyDecision, *, success: bool) -> float:
        """Apply the budget cost of an executed action and refresh the governance mode."""
        gov = _governance(state)
        cost = self._policy.action_cost(decision.risk, reversible=decision.reversible, failed=not success)
        budget = clamp(float(state.vector.safety_budget) - cost)
        state.vector.safety_budget = budget
        gov["counts"]["charged"] = round(float(gov["counts"].get("charged", 0.0)) + cost, 6)
        gov["mode"] = MODE_PRUDENT if budget < self._policy.prudent_threshold else MODE_NORMAL
        return cost

    def regenerate(self, state: CognitiveState) -> float:
        """Per-tick budget regeneration."""
        budget = clamp(float(state.vector.safety_budget) + self._policy.budget_regen_per_tick)
        state.vector.safety_budget = budget
        _governance(state)["mode"] = MODE_PRUDENT if budget < self._policy.prudent_threshold else MODE_NORMAL
        return budget

    def recover(self, state: CognitiveState, amount: Optional[float] = None) -> float:
        """Restore budget after a verified successful action."""
        budget = clamp(
            float(state.vector.safety_budget) + float(amount if amount is not None else self._policy.budget_recovery)
        )
        state.vector.safety_budget = budget
        return budget

    def sweep(self, state: CognitiveState, now: float) -> int:
        """Drop used/expired confirmations and stale pending entries; returns how many."""
        gov = _governance(state)
        removed = 0
        for token, record in list(gov["confirmations"].items()):
            expired = now - float(record.get("issued_at", 0.0)) > float(record.get("ttl_s", 0.0))
            if record.get("used") or expired:
                gov["confirmations"].pop(token, None)
                removed += 1
        horizon = now - 6.0 * float(self._policy.confirmation_ttl_s)
        for action_id, entry in list(gov["pending"].items()):
            if float(entry.get("at", 0.0)) < horizon:
                gov["pending"].pop(action_id, None)
                removed += 1
        return removed
