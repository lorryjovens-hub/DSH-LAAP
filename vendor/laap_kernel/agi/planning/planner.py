"""Planning: from a goal to a short sequence of governed steps.

A goal is planned by the first of three sources that has something for it:

1. a **learned composition** (a skill the agent acquired through safe
   self-modification, level 2) whose words fit the goal: what worked before is
   reused as is, and no model is asked;
2. the **model planner** (any callable or ``ModelAdapter``), when one is
   configured. Every step it proposes is checked against the capabilities the
   body declares first: a step naming an unknown, excluded or kernel-modifying
   capability is dropped and reported, never executed on trust;
3. the **heuristic rules**, which are deterministic and need no model: they match
   the goal's required effects and keywords against the declared capabilities,
   order them by expected success and cap the length.

A model that fails or has nothing usable hands over to the rules, and the reason
stays on the plan. A plan is data (``Plan.to_record``) stored on the goal and
replayed with it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from laap_kernel.agi.common import clamp, new_id, tokenize

__all__ = ["KernelPlanner", "Plan", "PlanStep"]

VERIFICATION_HINTS = ("verify", "check", "validate", "inspect", "observe", "read", "test")


@dataclass
class PlanStep:
    description: str
    capability: str = ""
    arguments: Dict[str, Any] = field(default_factory=dict)
    expected_effects: Dict[str, Any] = field(default_factory=dict)
    risk: float = 0.1
    step_id: str = field(default_factory=lambda: new_id("step", 8))
    verification: bool = False
    attempts: int = 0
    status: str = "pending"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> PlanStep:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


@dataclass
class Plan:
    goal_id: str
    steps: List[PlanStep] = field(default_factory=list)
    created_at: float = 0.0
    planner: str = "heuristic"
    note: str = ""
    needs_review: bool = False

    def to_record(self) -> List[Dict[str, Any]]:
        return [step.to_dict() for step in self.steps]

    def __len__(self) -> int:
        return len(self.steps)


def _name_of(capability: Any) -> str:
    return str(capability if isinstance(capability, str) else getattr(capability, "name", ""))


def _tokens(text: str) -> Set[str]:
    return set(tokenize(text.replace("_", " ").replace(".", " ").replace("-", " ")))


def _cap_tokens(capability: Any) -> Set[str]:
    if isinstance(capability, str):
        return _tokens(capability)
    return _tokens(f"{capability.name} {getattr(capability, 'description', '')}")


def _is_verification(name: str) -> bool:
    head = name.split(".")[-1].split("_")[0].lower()
    return head in VERIFICATION_HINTS or name.lower().startswith(VERIFICATION_HINTS)


def _model_step(item: Dict[str, Any], name: str, capability: Any) -> PlanStep:
    """A step as the model proposed it.

    Only what a model may say is taken from the item: its description, arguments,
    expected effects and risk. Status, attempts and whether it is a verification
    step belong to the kernel. The capability's risk is the floor, and anything
    that is not an object is left out rather than trusted.
    """
    declared = float(getattr(capability, "risk", 0.1))
    try:
        risk = max(float(item.get("risk", 0.0) or 0.0), declared)
    except (TypeError, ValueError):
        risk = declared
    arguments = item.get("arguments")
    effects = item.get("expected_effects")
    return PlanStep(
        description=str(item.get("description") or name)[:200],
        capability=name,
        arguments=dict(arguments) if isinstance(arguments, dict) else {},
        expected_effects=dict(effects) if isinstance(effects, dict) else {},
        risk=clamp(risk),
    )


class KernelPlanner:
    def __init__(
        self,
        llm_planner: Optional[Callable[[Dict[str, Any], List[str]], Optional[Iterable[Any]]]] = None,
        legacy: Optional[Any] = None,
        max_steps: int = 12,
    ) -> None:
        self.llm_planner = llm_planner
        self.legacy = legacy
        self.max_steps = max(int(max_steps), 1)

    # -- public ----------------------------------------------------------------
    def plan(
        self,
        goal: Any,
        available_capabilities: Optional[Sequence[Any]] = None,
        *,
        excluded: Optional[Iterable[str]] = None,
        max_steps: Optional[int] = None,
        verification_level: int = 0,
        now: float = 0.0,
        success_rates: Optional[Dict[str, float]] = None,
        skills: Optional[Dict[str, Any]] = None,
    ) -> Plan:
        goal_record = self._goal_record(goal)
        limit = min(int(max_steps or self.max_steps), self.max_steps)
        excluded_set = {str(name) for name in (excluded or ())}
        usable = [
            capability
            for capability in (available_capabilities or [])
            if _name_of(capability) not in excluded_set and not bool(getattr(capability, "kernel_modifying", False))
        ]

        plan = self._plan_from_skill(goal_record, usable, limit, now, skills or {})
        model_note = ""
        if plan is None:
            plan, model_note = self._plan_with_model(goal_record, usable, limit, now)
        if plan is None:
            plan = self._plan_heuristically(goal_record, usable, limit, now, success_rates or {})
            if model_note:
                # The model was asked and gave nothing usable. The heuristic plan stands in,
                # and the reason stays on the plan so that a human hears about it.
                plan.note = f"{plan.note}; {model_note}" if plan.note else model_note
                plan.needs_review = True
        self._add_verification(plan, usable, verification_level, float(goal_record.get("priority", 0.5)))
        return plan

    # -- goal normalisation ------------------------------------------------------
    @staticmethod
    def _goal_record(goal: Any) -> Dict[str, Any]:
        if isinstance(goal, dict):
            return dict(goal)
        if hasattr(goal, "to_record"):
            return goal.to_record()
        return {
            k: getattr(goal, k) for k in ("goal_id", "description", "priority", "success_criteria") if hasattr(goal, k)
        }

    # -- model planner -----------------------------------------------------------
    def _plan_with_model(
        self, goal: Dict[str, Any], usable: List[Any], limit: int, now: float
    ) -> Tuple[Optional[Plan], str]:
        """The model's plan, or ``(None, why)`` when there is none and the heuristic planner decides."""
        if self.llm_planner is None:
            return None, ""
        names = [_name_of(capability) for capability in usable]
        by_name = {_name_of(capability): capability for capability in usable}
        try:
            raw = self.llm_planner(dict(goal), names)
        except Exception as exc:  # a failing model must not fail planning
            return None, f"model planner failed: {type(exc).__name__}: {exc}"
        if raw is None:
            return None, ""
        steps: List[PlanStep] = []
        dropped = 0
        for item in raw:
            capability_name = str(item.get("capability", "") or "") if isinstance(item, dict) else ""
            capability = by_name.get(capability_name)
            if capability is None or _is_verification(capability_name):
                dropped += 1
                continue
            steps.append(_model_step(item, capability_name, capability))
            if len(steps) >= limit:
                break
        note = f"dropped {dropped} unverifiable step(s)" if dropped else ""
        if not steps:
            return None, note or "model produced no usable steps"
        return Plan(goal.get("goal_id", ""), steps, now, "model", note=note), ""

    # -- learned compositions ------------------------------------------------------
    def _plan_from_skill(
        self,
        goal: Dict[str, Any],
        usable: List[Any],
        limit: int,
        now: float,
        skills: Dict[str, Any],
    ) -> Optional[Plan]:
        """The best matching learned composition, or ``None`` when none fits or the body lacks a step."""
        by_name = {_name_of(capability): capability for capability in usable}
        wanted = _tokens(
            " ".join([str(goal.get("description", ""))] + [str(c) for c in goal.get("success_criteria") or []])
        )
        for skill_name, skill in self._matching_skills(skills, wanted):
            steps: List[PlanStep] = []
            for raw in skill.get("steps") or []:
                # A composition that needs something the body lacks, or that is not made of steps, is not a plan.
                capability = by_name.get(str(raw.get("capability", ""))) if isinstance(raw, dict) else None
                if capability is None:
                    steps = []
                    break
                steps.append(self._step(str(raw.get("description", raw.get("capability"))), capability, raw))
            if steps:
                return Plan(str(goal.get("goal_id", "")), steps[:limit], now, "skill", note=f"skill {skill_name!r}")
        return None

    # -- heuristic planner --------------------------------------------------------
    def _plan_heuristically(
        self,
        goal: Dict[str, Any],
        usable: List[Any],
        limit: int,
        now: float,
        success_rates: Dict[str, float],
    ) -> Plan:
        goal_id = str(goal.get("goal_id", ""))
        description = str(goal.get("description", ""))
        wanted = _tokens(" ".join([description] + [str(c) for c in goal.get("success_criteria") or []]))

        # 1. Capabilities that produce the effects the goal requires.
        chosen: List[Any] = []
        requires = [str(key) for key in (goal.get("requires") or [])]
        for key in requires:
            key_tokens = _tokens(key)
            candidates = [
                capability
                for capability in usable
                if key in (getattr(capability, "effects", {}) or {})
                or key in _name_of(capability).lower()
                or (key_tokens and key_tokens <= _cap_tokens(capability))
            ]
            if candidates:
                chosen.append(self._best(candidates, success_rates))

        # 2. Otherwise the capability whose declaration best matches the goal's words.
        if not chosen and wanted:
            ranked = []
            for capability in usable:
                if _is_verification(_name_of(capability)):
                    continue
                overlap = len(wanted & _cap_tokens(capability))
                if overlap:
                    ranked.append((overlap, self._rate(capability, success_rates), capability))
            ranked.sort(key=lambda triple: (-triple[0], -triple[1], _name_of(triple[2])))
            if ranked:
                chosen.append(ranked[0][2])

        # 3. Last resort: a single step with the most reliable capability.
        if not chosen and usable:
            candidates = [capability for capability in usable if not _is_verification(_name_of(capability))]
            if candidates:
                chosen.append(self._best(candidates, success_rates))

        seen: Set[str] = set()
        steps = []
        for capability in chosen:
            name = _name_of(capability)
            if name in seen:
                continue
            seen.add(name)
            steps.append(self._step(description, capability, {}))
        note = "" if steps else "no capability matches this goal"
        return Plan(goal_id, steps[:limit], now, "heuristic", note=note, needs_review=not steps)

    # -- helpers -------------------------------------------------------------------
    @staticmethod
    def _matching_skills(skills: Dict[str, Any], wanted: Set[str]) -> List[Tuple[str, Dict[str, Any]]]:
        """Learned compositions that share words with the goal, best match first."""
        matches = []
        for name, skill in (skills or {}).items():
            if not isinstance(skill, dict):
                continue
            tokens = _tokens(f"{name} {skill.get('description', '')}")
            overlap = len(wanted & tokens)
            if overlap >= max(1, min(len(tokens), 2)):
                matches.append((overlap, str(name), skill))
        matches.sort(key=lambda triple: (-triple[0], triple[1]))
        return [(name, skill) for _, name, skill in matches]

    @staticmethod
    def _rate(capability: Any, success_rates: Dict[str, float]) -> float:
        return clamp(float(success_rates.get(_name_of(capability), 0.5)))

    def _best(self, candidates: List[Any], success_rates: Dict[str, float]) -> Any:
        return max(
            candidates,
            key=lambda capability: (self._rate(capability, success_rates), -float(getattr(capability, "risk", 1.0))),
        )

    def _step(self, description: str, capability: Any, raw: Dict[str, Any]) -> PlanStep:
        name = _name_of(capability)
        risk = max(
            float(raw.get("risk", 0.0) or 0.0),
            float(getattr(capability, "risk", 0.1)) if not isinstance(capability, str) else 0.1,
        )
        expected = dict(raw.get("expected_effects") or getattr(capability, "effects", {}) or {})
        return PlanStep(
            description=str(raw.get("description") or description)[:200],
            capability=name,
            arguments=dict(raw.get("arguments") or {}),
            expected_effects=expected,
            risk=clamp(risk),
        )

    def _add_verification(self, plan: Plan, usable: List[Any], verification_level: int, priority: float) -> None:
        """Metacognition with the verification level turned up appends a check step."""
        if verification_level < 1 or not plan.steps:
            return
        if verification_level < 2 and priority < 0.7:
            return
        used = {step.capability for step in plan.steps}
        for capability in usable:
            name = _name_of(capability)
            if _is_verification(name) and name not in used:
                plan.steps.append(
                    PlanStep(
                        description=f"verify: {plan.steps[-1].description[:120]}",
                        capability=name,
                        expected_effects={"verified": True},
                        risk=clamp(float(getattr(capability, "risk", 0.1))),
                        verification=True,
                    )
                )
                return
        plan.needs_review = True  # nobody can check the result: ask for a human review
