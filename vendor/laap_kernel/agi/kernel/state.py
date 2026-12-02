"""Canonical cognitive state.

``CognitiveState`` is the only hot state in the kernel and holds nothing but
JSON-native data plus two small dataclasses (``StateVector``, ``GoalRef``).
Subsystems never own canonical values: they are stateless operators that receive
this state, which keeps hashing, rollback and replay exact (design doc §2-3).
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field, fields
from typing import Any, Dict, List, Optional

from laap_kernel.agi.common import canonical_json, clamp

__all__ = [
    "NEED_FIELDS",
    "ActionContext",
    "CognitiveState",
    "GoalRef",
    "StateVector",
    "canonical_base",
    "clamp",
    "default_values",
]

#: PSI need name -> StateVector attribute. Need fields are *intensities*:
#: 0 means fully satisfied, 1 means maximally urgent.
NEED_FIELDS: Dict[str, str] = {
    "certainty": "certainty_need",
    "competence": "competence_need",
    "curiosity": "curiosity",
    "relatedness": "relatedness_need",
    "growth": "growth_need",
    "maintenance": "maintenance_need",
}


def default_values() -> Dict[str, float]:
    """Neutral starting value ordering; changing it needs owner authorization."""
    return {"safety": 0.9, "integrity": 0.8, "helpfulness": 0.6, "growth": 0.4, "curiosity": 0.3}


def canonical_base() -> Dict[str, Any]:
    """The document every replay starts from (design doc §4).

    It is a plain, time-independent ``CognitiveState`` document so that the
    genesis operations, computed against it, carry all initial facts.
    """
    return CognitiveState(agent_id="", name="", created_at=0.0).to_dict()


@dataclass
class GoalRef:
    """Read-only view of the goal currently in attention (derived from ``goals``)."""

    goal_id: str = ""
    description: str = ""
    source: str = "external"
    priority: float = 0.5
    progress: float = 0.0
    status: str = "pending"

    def to_dict(self) -> Dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> GoalRef:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


@dataclass
class StateVector:
    """Continuous control variables.

    ``arousal``/``valence``/``uncertainty`` are affect control signals,
    ``*_need``/``curiosity`` are PSI need intensities, ``self_presence`` is how
    well the system can currently predict itself (1 - self-prediction
    uncertainty) and ``agency`` is the share of recent actions it initiated
    itself. All of them are computable control state, not claims about
    phenomenal experience.
    """

    arousal: float = 0.30
    valence: float = 0.50  # 0.5 is neutral: a new kernel is neither pleased nor displeased
    uncertainty: float = 0.50
    curiosity: float = 0.40
    autonomy: float = 0.50
    competence_need: float = 0.30
    relatedness_need: float = 0.20
    growth_need: float = 0.40
    certainty_need: float = 0.30
    maintenance_need: float = 0.20
    attention: float = 0.50
    prediction_error: float = 0.00
    self_presence: float = 0.50
    world_confidence: float = 0.50
    agency: float = 0.50
    safety_budget: float = 1.00
    resource_budget: float = 1.00

    def normalized(self) -> StateVector:
        data = {f.name: clamp(getattr(self, f.name)) for f in fields(self)}
        return StateVector(**data)

    def to_dict(self) -> Dict[str, float]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> StateVector:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})

    def get(self, name: str) -> float:
        return float(getattr(self, name))

    def set(self, name: str, value: float) -> None:
        setattr(self, name, clamp(value))


@dataclass
class ActionContext:
    """Governance view of an action.

    Kept for callers that build a context without an ``embodiment.Action``;
    ``Action`` satisfies the same attribute shape and is what the kernel uses.
    """

    action_id: str = ""
    capability: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    expected_effects: Dict[str, Any] = field(default_factory=dict)
    risk: float = 0.0
    reversible: bool = True
    authorization: str = "system"
    goal_id: str = ""

    def __post_init__(self) -> None:
        if not self.action_id:
            self.action_id = f"act_{uuid.uuid4().hex[:12]}"


@dataclass
class CognitiveState:
    agent_id: str
    name: str
    continuity_epoch: int = 0
    created_at: float = field(default_factory=time.time)
    state_version: int = 0
    last_event_id: str = ""
    active_goal: GoalRef = field(default_factory=GoalRef)
    active_goal_id: str = ""
    goals: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    vector: StateVector = field(default_factory=StateVector)
    attention_target: str = "idle"
    workspace: List[Dict[str, Any]] = field(default_factory=list)
    identity: Dict[str, Any] = field(default_factory=dict)
    values: Dict[str, float] = field(default_factory=dict)
    self_model: Dict[str, Any] = field(default_factory=dict)
    world_state: Dict[str, Any] = field(default_factory=dict)
    memory_context: List[Dict[str, Any]] = field(default_factory=list)
    meta_state: Dict[str, Any] = field(default_factory=dict)
    embodiment: Dict[str, Any] = field(default_factory=dict)
    governance: Dict[str, Any] = field(default_factory=dict)
    lifecycle: str = "booting"

    def __post_init__(self) -> None:
        if not self.identity:
            self.identity = {
                "agent_id": self.agent_id,
                "name": self.name,
                "origin": "laap",
                "created_at": self.created_at,
                "immutable_facts": {"agent_id": self.agent_id, "origin": "laap"},
            }
        if not self.values:
            self.values = default_values()

    # -- serialization -----------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        """JSON-native view. Nested containers are returned by reference."""
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["active_goal"] = self.active_goal.to_dict()
        data["vector"] = self.vector.to_dict()
        return data

    def canonical_dict(self) -> Dict[str, Any]:
        data = self.to_dict()
        data.pop("last_event_id", None)  # bookkeeping, not part of the identity of a state
        return data

    def state_hash(self) -> str:
        return hashlib.sha256(canonical_json(self.canonical_dict()).encode("utf-8")).hexdigest()

    def snapshot(self) -> Dict[str, Any]:
        """Independent deep copy that is safe to hand to a serializer."""
        return json.loads(canonical_json(self.to_dict()))

    @classmethod
    def from_snapshot(cls, data: Dict[str, Any]) -> CognitiveState:
        known = {f.name for f in fields(cls)}
        payload = {k: v for k, v in (data or {}).items() if k in known}
        payload["vector"] = StateVector.from_dict(payload.get("vector") or {})
        payload["active_goal"] = GoalRef.from_dict(payload.get("active_goal") or {})
        return cls(**payload)

    # -- invariants maintained by the engine --------------------------------
    def normalize(self) -> None:
        """Clamp the vector and re-derive the ``active_goal`` view."""
        self.vector = self.vector.normalized()
        goal = self.goals.get(self.active_goal_id) if self.active_goal_id else None
        if goal is None:
            self.active_goal_id = ""
            self.active_goal = GoalRef()
            return
        self.active_goal = GoalRef(
            goal_id=self.active_goal_id,
            description=str(goal.get("description", "")),
            source=str(goal.get("source", "external")),
            priority=clamp(float(goal.get("priority", 0.5))),
            progress=clamp(float(goal.get("progress", 0.0))),
            status=str(goal.get("status", "pending")),
        )

    # -- convenience --------------------------------------------------------
    def goal(self, goal_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        key = goal_id if goal_id is not None else self.active_goal_id
        return self.goals.get(key) if key else None
