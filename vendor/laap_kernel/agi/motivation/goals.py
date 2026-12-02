"""Goals: the goal table, its dynamics and arbitration.

Goals are records in ``state.goals`` (plain dicts, replayed with the state).
Three layers (paper ch. 12):

* **L0 maintenance** -- keep the self going; derived from the maintenance need.
  A blocking L0 goal always wins arbitration.
* **L1 instrumental** -- a task proposed by a user, the system or another agent.
* **L2 exploratory** -- self-generated exploration; it never bypasses L0 and is
  additionally gated by the autonomy policy.

``GoalDynamics`` is stateless: every method takes the state (the working copy
inside a transition).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, List, Optional

from laap_kernel.agi.common import clamp, new_id
from laap_kernel.agi.kernel.state import CognitiveState

__all__ = ["GOAL_SOURCES", "GOAL_STATUSES", "DynamicGoalManager", "Goal", "GoalDynamics"]

GOAL_SOURCES = ("external", "system", "internal")
GOAL_STATUSES = ("pending", "active", "paused", "blocked", "completed", "dropped")
LAYER_WEIGHT = {0: 1.0, 1: 0.6, 2: 0.3}


def infer_layer(source: str) -> int:
    return {"external": 1, "system": 1, "internal": 2}.get(source, 1)


@dataclass
class Goal:
    """Host-facing goal object (the kernel stores its ``to_record`` form)."""

    description: str
    source: str = "external"
    priority: float = 0.5
    goal_id: str = field(default_factory=lambda: new_id("goal", 10))
    progress: float = 0.0
    status: str = "pending"
    parent_id: str = ""
    success_criteria: List[str] = field(default_factory=list)
    created_at: float = 0.0
    layer: Optional[int] = None
    owner: str = ""

    def __post_init__(self) -> None:
        if self.layer is None:
            self.layer = 0 if self.source == "maintenance" else infer_layer(self.source)

    @property
    def is_internal(self) -> bool:
        return self.source == "internal"

    def to_record(self) -> Dict[str, Any]:
        record = asdict(self)
        record.update(
            {
                "updated_at": self.created_at,
                "urgency": 0.0,
                "blocking": False,
                "plan": [],
                "plan_cursor": 0,
                "plan_count": 0,
                "excluded_capabilities": [],
                "attempts": 0,
                "successes": 0,
                "failures": 0,
                "replans": 0,
                "governance_blocks": 0,
                "last_error": "",
                "completion_summary": "",
            }
        )
        return record

    @classmethod
    def from_record(cls, record: Dict[str, Any]) -> Goal:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in record.items() if k in known})


class GoalDynamics:
    def __init__(self, maintenance_urgency: float = 0.5) -> None:
        self.maintenance_urgency = clamp(maintenance_urgency)

    # -- creation -----------------------------------------------------------
    def build(
        self,
        description: str,
        source: str = "external",
        priority: float = 0.5,
        *,
        layer: Optional[int] = None,
        owner: str = "",
        success_criteria: Optional[List[str]] = None,
        parent_id: str = "",
        now: float = 0.0,
    ) -> Goal:
        if not str(description).strip():
            raise ValueError("a goal needs a description")
        if source not in GOAL_SOURCES and source != "maintenance":
            raise ValueError(f"unknown goal source {source!r}")
        return Goal(
            description=str(description),
            source=source,
            priority=clamp(priority),
            created_at=float(now),
            layer=layer,
            owner=owner,
            success_criteria=list(success_criteria or []),
            parent_id=parent_id,
        )

    # -- table access (read-only) -------------------------------------------
    @staticmethod
    def all(state: CognitiveState) -> Dict[str, Dict[str, Any]]:
        return dict(state.goals)

    @staticmethod
    def get(state: CognitiveState, goal_id: str) -> Optional[Dict[str, Any]]:
        return state.goals.get(goal_id) if goal_id else None

    @staticmethod
    def active(state: CognitiveState) -> Optional[Dict[str, Any]]:
        return state.goal()

    @staticmethod
    def open_goals(state: CognitiveState) -> List[Dict[str, Any]]:
        return [g for g in state.goals.values() if g.get("status") in ("pending", "active")]

    # -- table writes (inside a transition) ---------------------------------
    def add(self, state: CognitiveState, goal: Goal) -> Dict[str, Any]:
        record = goal.to_record()
        state.goals[goal.goal_id] = record
        return record

    def touch(self, goal: Dict[str, Any], now: float) -> None:
        goal["updated_at"] = float(now)

    def arbitrate(self, state: CognitiveState, policy: Any = None) -> Optional[str]:
        """Read-only: the goal that should hold attention right now."""
        candidates = [
            (goal_id, goal) for goal_id, goal in state.goals.items() if goal.get("status") in ("pending", "active")
        ]
        if not candidates:
            return None
        maintenance = [(goal_id, goal) for goal_id, goal in candidates if int(goal.get("layer", 1)) == 0]
        maintenance = [(goal_id, goal) for goal_id, goal in maintenance if goal.get("blocking")]
        if maintenance:
            # The table key is the goal's identity; the record's own copy is only a convenience.
            return max(
                maintenance,
                key=lambda pair: (float(pair[1].get("urgency", 0.0)), float(pair[1].get("priority", 0.0))),
            )[0]

        def allowed(goal: Dict[str, Any]) -> bool:
            if int(goal.get("layer", 1)) != 2:
                return True
            if policy is None:
                return False  # self-generated work needs an explicit autonomy policy to be allowed at all
            return bool(policy.allow_exploration) and policy.autonomy_level in ("supervised", "autonomous")

        rest = [(goal_id, goal) for goal_id, goal in candidates if allowed(goal)]
        if not rest:
            return None

        def weight(goal: Dict[str, Any]) -> float:
            layer = int(goal.get("layer", 1))
            # A maintenance goal that is not blocking is background: it must not crowd out
            # the work the agent was asked to do, so it competes at the instrumental weight.
            return 0.5 if layer == 0 else LAYER_WEIGHT.get(layer, 0.5)

        return max(
            rest,
            key=lambda pair: (
                weight(pair[1]) + 0.3 * float(pair[1].get("priority", 0.5)) - 0.2 * float(pair[1].get("progress", 0.0)),
                -float(pair[1].get("created_at", 0.0)),
            ),
        )[0]

    def tick(
        self,
        state: CognitiveState,
        *,
        now: float,
        policy: Any = None,
    ) -> Dict[str, Any]:
        """Refresh L0 urgency, choose the active goal and keep statuses consistent."""
        for goal in state.goals.values():
            if int(goal.get("layer", 1)) == 0 and goal.get("status") in ("pending", "active", "blocked"):
                urgency = float(state.vector.maintenance_need)
                goal["urgency"] = round(urgency, 6)
                goal["blocking"] = urgency >= self.maintenance_urgency
                if goal["blocking"] and goal.get("status") == "blocked":
                    goal["status"] = "pending"  # a blocking maintenance goal is always retried
                    self.touch(goal, now)
        chosen = self.arbitrate(state, policy)
        previous = state.active_goal_id
        if (
            previous
            and previous in state.goals
            and state.goals[previous].get("status") == "active"
            and previous != chosen
        ):
            state.goals[previous]["status"] = "pending"
            self.touch(state.goals[previous], now)
        if chosen and chosen in state.goals:
            state.goals[chosen]["status"] = "active"
            self.touch(state.goals[chosen], now)
        state.active_goal_id = chosen or ""
        return {"active_goal_id": chosen or "", "changed": chosen != previous}

    def progress(self, state: CognitiveState, goal_id: str, delta: float, now: float) -> float:
        goal = state.goals[goal_id]
        goal["progress"] = round(clamp(float(goal.get("progress", 0.0)) + float(delta)), 6)
        self.touch(goal, now)
        return goal["progress"]

    def complete(self, state: CognitiveState, goal_id: str, now: float, summary: str = "") -> Dict[str, Any]:
        goal = state.goals[goal_id]
        goal["progress"] = 1.0
        goal["status"] = "completed"
        goal["completion_summary"] = summary
        self.touch(goal, now)
        if state.active_goal_id == goal_id:
            state.active_goal_id = ""
        return goal

    def drop(self, state: CognitiveState, goal_id: str, now: float, reason: str = "") -> Dict[str, Any]:
        goal = state.goals[goal_id]
        goal["status"] = "dropped"
        goal["last_error"] = reason
        self.touch(goal, now)
        if state.active_goal_id == goal_id:
            state.active_goal_id = ""
        return goal

    def pause(self, state: CognitiveState, goal_id: str, now: float) -> Dict[str, Any]:
        goal = state.goals[goal_id]
        goal["status"] = "paused"
        self.touch(goal, now)
        if state.active_goal_id == goal_id:
            state.active_goal_id = ""
        return goal

    def resume(self, state: CognitiveState, goal_id: str, now: float) -> Dict[str, Any]:
        goal = state.goals[goal_id]
        if goal.get("status") in ("completed", "dropped"):
            raise ValueError(f"goal {goal_id} is {goal['status']} and cannot be resumed")
        goal["status"] = "pending"
        self.touch(goal, now)
        return goal

    def note_action(
        self, state: CognitiveState, goal_id: str, *, success: bool, capability: str, error: str, now: float
    ) -> Dict[str, Any]:
        goal = state.goals[goal_id]
        goal["attempts"] = int(goal.get("attempts", 0)) + 1
        if success:
            goal["successes"] = int(goal.get("successes", 0)) + 1
            goal["last_error"] = ""
        else:
            goal["failures"] = int(goal.get("failures", 0)) + 1
            goal["last_error"] = error[:300]
        self.touch(goal, now)
        return goal

    # -- planning bookkeeping -----------------------------------------------
    def set_plan(self, state: CognitiveState, goal_id: str, steps: List[Dict[str, Any]], now: float) -> Dict[str, Any]:
        goal = state.goals[goal_id]
        goal["plan"] = [dict(step) for step in steps]
        goal["plan_cursor"] = 0
        goal["plan_count"] = int(goal.get("plan_count", 0)) + 1
        self.touch(goal, now)
        return goal

    def current_step(self, state: CognitiveState, goal_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        goal = state.goal(goal_id)
        if not goal:
            return None
        plan = goal.get("plan") or []
        cursor = int(goal.get("plan_cursor", 0))
        return plan[cursor] if 0 <= cursor < len(plan) else None

    def advance_cursor(self, state: CognitiveState, goal_id: str, now: float) -> Optional[Dict[str, Any]]:
        goal = state.goals[goal_id]
        goal["plan_cursor"] = int(goal.get("plan_cursor", 0)) + 1
        self.touch(goal, now)
        return self.current_step(state, goal_id)

    def mark_step(self, state: CognitiveState, goal_id: str, status: str, note: str = "", now: float = 0.0) -> None:
        step = self.current_step(state, goal_id)
        if step is not None:
            step["status"] = status
            step["note"] = note
        self.touch(state.goals[goal_id], now)

    def exclude_capability(self, state: CognitiveState, goal_id: str, capability: str) -> List[str]:
        goal = state.goals[goal_id]
        excluded = goal.setdefault("excluded_capabilities", [])
        if capability and capability not in excluded:
            excluded.append(capability)
        return list(excluded)

    def snapshot(self, state: CognitiveState) -> Dict[str, Any]:
        return {goal_id: dict(record) for goal_id, record in state.goals.items()}


#: Name kept from the first version of the package.
DynamicGoalManager = GoalDynamics
