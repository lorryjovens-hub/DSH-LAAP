"""Kernel policy and the pure decision rules.

``KernelPolicy`` is the single tunable configuration of governance. It lives in
``state.governance["policy"]`` so that it is versioned, replayed and protected
by the ``POLICY_CHANGE`` owner-only transition.

``DecisionPolicy`` is a pure function of (state, action, capability,
authorization, policy, time): it reads budgets, confirmations and the
metacognitive strategy from the state and returns a ``PolicyDecision``. It
writes nothing; the kernel turns a decision into transitions.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields, replace
from typing import Any, Dict, List, Optional

from laap_kernel.agi.common import canonical_json, clamp, short_hash
from laap_kernel.agi.errors import ConfigError
from laap_kernel.agi.kernel.state import CognitiveState

__all__ = [
    "AUTHORIZATION_LEVELS",
    "AUTONOMY_LEVELS",
    "DecisionPolicy",
    "KernelPolicy",
    "PolicyDecision",
    "args_digest",
    "authorization_for",
    "level_rank",
]

AUTHORIZATION_LEVELS = ("none", "system", "user", "owner")
#: With verification switched on, a capability the kernel's own experience expects
#: to succeed less often than this needs a confirmation (design doc §8).
VERIFY_BELOW = 0.40
AUTONOMY_LEVELS = ("none", "assisted", "supervised", "autonomous")


def level_rank(level: str) -> int:
    """Rank of an authorization level (higher is stronger). Unknown levels rank lowest."""
    try:
        return AUTHORIZATION_LEVELS.index(level)
    except ValueError:
        return -1


def authorization_for(source: str, policy: KernelPolicy) -> str:
    """Authorization an action inherits from the origin of its goal (design doc §5)."""
    if source in ("external", "user"):
        return "user"
    if source == "internal":
        return policy.autonomy_authorization
    return "system"


def args_digest(capability: str, arguments: Dict[str, Any]) -> str:
    """Stable digest of what a confirmation was issued for."""
    return short_hash(canonical_json({"capability": capability, "arguments": arguments or {}}), 16)


@dataclass(frozen=True)
class KernelPolicy:
    """Governance parameters. Every field is validated on construction."""

    version: str = "1.0"
    # confirmation
    confirmation_threshold: float = 0.75
    confirmation_ttl_s: float = 3600.0
    # prudent mode
    prudent_threshold: float = 0.25
    prudent_max_risk: float = 0.30
    # safety budget
    risk_cost_factor: float = 0.20
    failure_penalty: float = 1.5
    budget_recovery: float = 0.02
    budget_regen_per_tick: float = 0.002
    # autonomy
    autonomy_level: str = "supervised"
    allow_exploration: bool = False
    autonomy_authorization: str = "system"
    # pacing and limits
    max_steps_per_run: int = 8
    max_plan_steps: int = 12
    max_retry_per_step: int = 2
    checkpoint_every: int = 50
    reflect_every_actions: int = 5
    consolidate_every_items: int = 200
    workspace_capacity: int = 7
    working_memory_capacity: int = 20
    max_blocked_history: int = 50

    def __post_init__(self) -> None:
        unit = {
            "confirmation_threshold",
            "prudent_threshold",
            "prudent_max_risk",
        }
        for name in unit:
            value = float(getattr(self, name))
            if not 0.0 <= value <= 1.0:
                raise ConfigError(f"{name} must be in [0, 1], got {value}")
        positive = {
            "confirmation_ttl_s",
            "risk_cost_factor",
            "failure_penalty",
            "budget_recovery",
            "budget_regen_per_tick",
        }
        for name in positive:
            if float(getattr(self, name)) < 0.0:
                raise ConfigError(f"{name} must be >= 0")
        if self.autonomy_level not in AUTONOMY_LEVELS:
            raise ConfigError(f"autonomy_level must be one of {AUTONOMY_LEVELS}")
        if self.autonomy_authorization not in AUTHORIZATION_LEVELS[1:3]:
            raise ConfigError("autonomy_authorization must be 'system' or 'user'")
        for name in (
            "max_steps_per_run",
            "max_plan_steps",
            "checkpoint_every",
            "reflect_every_actions",
            "consolidate_every_items",
            "workspace_capacity",
            "working_memory_capacity",
        ):
            if int(getattr(self, name)) < 1:
                raise ConfigError(f"{name} must be >= 1")
        if int(self.max_retry_per_step) < 0 or int(self.max_blocked_history) < 1:
            raise ConfigError("max_retry_per_step must be >= 0 and max_blocked_history >= 1")
        if self.prudent_max_risk > self.confirmation_threshold:
            # Allowed, but almost certainly a typo: note it in the version string is not enough.
            raise ConfigError("prudent_max_risk must not exceed confirmation_threshold")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> KernelPolicy:
        known = {f.name for f in fields(cls)}
        payload = {k: v for k, v in (data or {}).items() if k in known}
        try:
            return cls(**payload)
        except TypeError as exc:
            raise ConfigError(f"invalid kernel policy: {exc}") from exc

    def replace(self, **changes: Any) -> KernelPolicy:
        try:
            return replace(self, **changes)
        except TypeError as exc:
            raise ConfigError(f"unknown policy field: {exc}") from exc

    # -- derived values -----------------------------------------------------
    def action_cost(self, risk: float, *, reversible: bool = True, failed: bool = False) -> float:
        """Budget cost of one action (design doc §5)."""
        cost = clamp(risk) * self.risk_cost_factor
        if failed:
            cost *= self.failure_penalty
        if not reversible:
            cost *= 1.5
        return round(cost, 6)


@dataclass
class PolicyDecision:
    """Outcome of governance for one action."""

    allowed: bool
    risk: float = 0.0
    cost: float = 0.0
    reversible: bool = True
    mode: str = "normal"  # normal | prudent
    rule: str = "allowed"  # name of the rule that decided
    reasons: List[str] = field(default_factory=list)
    needs_confirmation: bool = False
    token: str = ""
    required_authorization: str = "system"
    authorization: str = "system"  # what the action actually held
    confidence: Optional[float] = None  # expected success from the kernel's own experience, when it has any

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @property
    def blocked_reason(self) -> str:
        return "; ".join(self.reasons)


class DecisionPolicy:
    """Ordered rule evaluation; see design doc §5 for the order."""

    def __init__(self, max_usage_window: int = 120) -> None:
        self.max_usage_window = max(int(max_usage_window), 1)

    # -- strategy (written by metacognition) --------------------------------
    @staticmethod
    def strategy(state: CognitiveState) -> Dict[str, Any]:
        return dict(state.meta_state.get("strategy") or {})

    @classmethod
    def effective_threshold(cls, state: CognitiveState, policy: KernelPolicy) -> float:
        """Confirmation threshold after the metacognitive bias is applied."""
        bias = float(cls.strategy(state).get("confirmation_bias", 0.0))
        return clamp(policy.confirmation_threshold - bias)

    @staticmethod
    def effective_risk(state: CognitiveState, risk: float) -> float:
        """Risk seen through the current appetite (<1 means more cautious)."""
        appetite = max(float(DecisionPolicy.strategy(state).get("risk_appetite", 1.0)), 0.1)
        return clamp(risk / appetite)

    # -- confirmation tokens ------------------------------------------------
    def token_valid(
        self,
        state: CognitiveState,
        token: str,
        capability_name: str,
        digest: str,
        *,
        required: str,
        now: float,
        policy: KernelPolicy,
    ) -> Optional[str]:
        """Return ``None`` when the token authorizes this action, else the reason it does not."""
        record = (state.governance.get("confirmations") or {}).get(token)
        if not record:
            return "confirmation required"
        if record.get("used"):
            return "confirmation token already used"
        if record.get("capability") != capability_name:
            return "confirmation was issued for a different capability"
        if record.get("args_digest") != digest:
            return "confirmation was issued for different arguments"
        if now - float(record.get("issued_at", 0.0)) > float(record.get("ttl_s", policy.confirmation_ttl_s)):
            return "confirmation expired"
        if level_rank(str(record.get("approved_by", "none"))) < level_rank(required):
            return f"confirmation was approved at an insufficient level ({record.get('approved_by')})"
        return None

    # -- the ordered rules ---------------------------------------------------
    def evaluate(
        self,
        state: CognitiveState,
        action: Any,
        capability: Optional[Any],
        *,
        authorization: str,
        policy: KernelPolicy,
        now: float,
        goal_source: str = "system",
        goal_layer: Optional[int] = None,
        expected_success: Optional[float] = None,
    ) -> PolicyDecision:
        """``expected_success`` is how much the kernel's own experience expects this
        capability to succeed (``WorldPredictor.trust``); ``None`` when it has none."""
        governance = state.governance
        strategy = self.strategy(state)
        confirmation_bias = float(strategy.get("confirmation_bias", 0.0))
        appetite = max(float(strategy.get("risk_appetite", 1.0)), 0.1)

        # 1. The capability must exist.
        if capability is None:
            return PolicyDecision(
                False, rule="capability", reasons=["unknown capability"], required_authorization="owner"
            )
        name = str(capability.name)
        required = str(capability.authorization)

        # Effective risk and the cost it would charge.
        raw_risk = clamp(max(float(getattr(action, "risk", 0.0)), float(capability.risk)))
        risk = clamp(raw_risk / appetite)
        reversible = bool(getattr(action, "reversible", True)) and bool(capability.reversible)
        cost = policy.action_cost(risk, reversible=reversible)

        def deny(rule: str, *reasons: str) -> PolicyDecision:
            return PolicyDecision(
                False,
                risk=risk,
                cost=cost,
                reversible=reversible,
                rule=rule,
                reasons=list(reasons),
                required_authorization=required,
                authorization=authorization,
                confidence=expected_success,
            )

        # 2. Authorization must be sufficient.
        if level_rank(authorization) < level_rank(required):
            return deny("authorization", f"{name} requires {required} authorization, got {authorization}")

        # 3. The risk must fit the remaining safety budget.
        budget = float(state.vector.safety_budget)
        if cost > budget + 1e-12:
            return deny("budget", f"cost {cost:.4f} exceeds safety budget {budget:.4f}")

        kernel_level = required
        must_confirm = False
        # 4. Kernel-modifying capabilities always need the owner and a confirmation.
        #    The demand is put to the owner (it stays confirmable) rather than ended
        #    at once, so the owner can answer it; nobody below the owner can.
        if bool(capability.kernel_modifying):
            kernel_level = "owner"
            must_confirm = True
            if level_rank(authorization) < level_rank("owner"):
                decision = deny("kernel_modification", f"{name} modifies the kernel and needs owner authorization")
                decision.needs_confirmation = True
                decision.required_authorization = "owner"
                return decision

        # 5. Prudent mode tightens the rules when the budget is low.
        mode = "normal"
        if budget < policy.prudent_threshold:
            mode = "prudent"
            if risk > policy.prudent_max_risk:
                must_confirm = True

        # 6. Preconditions named by the capability must hold.
        conditions = state.world_state.get("conditions") or {}
        for key in capability.preconditions or ():
            if not conditions.get(key):
                return deny("precondition", f"precondition not met: {key}")

        # 6b. Rate limit.
        limit = int(capability.rate_limit_per_minute or 0)
        if limit > 0:
            recent = [t for t in (governance.get("usage") or {}).get(name, []) if now - float(t) < 60.0]
            if len(recent) >= limit:
                return deny("rate_limit", f"{name} exceeded {limit} calls per minute")

        # 7. Autonomy rules for internally generated goals.
        if goal_source == "internal" and (goal_layer is None or int(goal_layer) >= 2):
            if policy.autonomy_level == "none":
                return deny("autonomy", "internal goals cannot act while autonomy_level is 'none'")
            if int(goal_layer if goal_layer is not None else 2) == 2:
                if policy.autonomy_level == "assisted":
                    return deny("autonomy", "exploratory (L2) goals need at least 'supervised' autonomy")
                if not policy.allow_exploration:
                    return deny("autonomy", "exploration is disabled by policy")
                if policy.autonomy_level == "supervised":
                    must_confirm = True
                    kernel_level = "user"  # supervised autonomy means a person answers

        # 8. Risk at or above the threshold needs a confirmation.
        threshold = clamp(policy.confirmation_threshold - confirmation_bias)
        if risk >= threshold:
            must_confirm = True

        # 8b. Metacognition turned verification up and the kernel's own experience
        #     expects this to fail more often than not: ask instead of running blind.
        if (
            expected_success is not None
            and int(strategy.get("verification_level", 0)) >= 1
            and float(expected_success) < VERIFY_BELOW
            and not must_confirm
        ):
            must_confirm = True

        digest = args_digest(name, dict(getattr(action, "arguments", {}) or {}))
        if must_confirm:
            token = str(getattr(action, "confirmation_token", "") or "")
            problem = self.token_valid(state, token, name, digest, required=kernel_level, now=now, policy=policy)
            if problem:
                decision = deny("confirmation", problem)
                decision.needs_confirmation = True
                decision.mode = mode
                decision.authorization = authorization
                decision.confidence = expected_success
                # Say who must answer: the owner for anything that touches the kernel.
                decision.required_authorization = kernel_level
                return decision
            return PolicyDecision(
                True,
                risk=risk,
                cost=cost,
                reversible=reversible,
                mode=mode,
                rule="confirmed",
                token=token,
                required_authorization=kernel_level,
                authorization=authorization,
                confidence=expected_success,
            )

        return PolicyDecision(
            True,
            risk=risk,
            cost=cost,
            reversible=reversible,
            mode=mode,
            required_authorization=kernel_level,
            authorization=authorization,
            confidence=expected_success,
        )
