"""Self-model: what the system believes about its own competence.

Everything is derived from ``state.self_model`` and updated by the observe
transition, so the self-model is replayed from the log like the rest of the
kernel. Three parts:

* **skills** -- a Beta(2,2) posterior per capability (mean success probability
  plus the observation count that backs it);
* **calibration** -- a running Brier score and an overconfidence estimate,
  i.e. whether stated confidences match outcomes;
* **blind spots** -- capabilities where the model's confidence and its real
  success rate diverge; the paper's "knowing that it does not know".

These are statistics about competence. ``self_presence`` in the state vector is
a control variable computed from them, not a claim about experience.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, Dict, List, Optional

from laap_kernel.agi.common import clamp
from laap_kernel.agi.kernel.state import CognitiveState

__all__ = ["SelfModel", "SkillEstimate"]

_PRIOR_SUCCESSES = 1.0
_PRIOR_FAILURES = 1.0
_HISTORY = 64


@dataclass
class SkillEstimate:
    """Beta posterior over the success probability of one capability."""

    observations: int = 0
    successes: int = 0
    predicted_sum: float = 0.0  # sum of confidences stated before acting
    error_sum: float = 0.0  # sum of prediction errors
    last_used: float = 0.0

    @property
    def mean(self) -> float:
        return (self.successes + _PRIOR_SUCCESSES) / (self.observations + _PRIOR_SUCCESSES + _PRIOR_FAILURES)

    @property
    def expected_success(self) -> float:
        """Mean confidence stated before acting (what the system expected of itself)."""
        return self.predicted_sum / self.observations if self.observations else 0.5

    @property
    def actual_success(self) -> float:
        return self.successes / self.observations if self.observations else 0.5

    @property
    def mean_error(self) -> float:
        return self.error_sum / self.observations if self.observations else 0.0

    def update(self, success: bool, *, predicted: float = 0.5, error: float = 0.0, now: float = 0.0) -> float:
        self.observations += 1
        self.successes += int(bool(success))
        self.predicted_sum += clamp(predicted)
        self.error_sum += clamp(error)
        self.last_used = float(now)
        return self.mean

    def to_dict(self) -> Dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> SkillEstimate:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


def _model(state: CognitiveState) -> Dict[str, Any]:
    model = state.self_model
    model.setdefault("skills", {})
    model.setdefault("tool_reliability", {})
    model.setdefault("blindspots", {})
    calibration = model.setdefault("calibration", {})
    calibration.setdefault("brier_sum", 0.0)
    calibration.setdefault("overconfidence_sum", 0.0)
    calibration.setdefault("n", 0)
    calibration.setdefault("history", [])
    verification = model.setdefault("verification", {})
    verification.setdefault("run", 0)
    verification.setdefault("caught", 0)
    return model


def _skill(table: Dict[str, Any], name: str) -> SkillEstimate:
    return SkillEstimate.from_dict(table.get(name, {}))


def _put(table: Dict[str, Any], name: str, skill: SkillEstimate) -> None:
    table[name] = skill.to_dict()


class SelfModel:
    """Stateless operator over ``state.self_model``."""

    def init(self, state: CognitiveState) -> None:
        """Create every container of the self-model schema on a fresh state."""
        _model(state)

    # -- prediction ---------------------------------------------------------
    def predict_success(
        self, state: CognitiveState, capability: str, context: Optional[Dict[str, Any]] = None
    ) -> float:
        skill = _skill(_model(state)["skills"], capability)
        if skill.observations == 0:
            return 0.5
        return float(min(0.99, max(0.01, skill.mean)))

    # -- updates (inside a transition) -------------------------------------
    def update(
        self,
        state: CognitiveState,
        capability: str,
        success: bool,
        tool: Optional[str] = None,
        *,
        predicted: float = 0.5,
        error: float = 0.0,
        now: float = 0.0,
    ) -> float:
        model = _model(state)
        skill = _skill(model["skills"], capability)
        skill.update(success, predicted=predicted, error=error, now=now)
        _put(model["skills"], capability, skill)
        if tool and tool != capability:
            reliability = _skill(model["tool_reliability"], tool)
            reliability.update(success, predicted=predicted, error=error, now=now)
            _put(model["tool_reliability"], tool, reliability)
        return skill.mean

    def record_prediction(self, state: CognitiveState, confidence: float, outcome: bool) -> float:
        """Fold one stated confidence into the calibration accumulators; returns the Brier score."""
        model = _model(state)
        calibration = model["calibration"]
        stated = clamp(confidence)
        brier = (stated - (1.0 if outcome else 0.0)) ** 2
        calibration["brier_sum"] = float(calibration["brier_sum"]) + brier
        calibration["overconfidence_sum"] = float(calibration["overconfidence_sum"]) + (
            stated - (1.0 if outcome else 0.0)
        )
        calibration["n"] = int(calibration["n"]) + 1
        history = list(calibration["history"] or [])[-(_HISTORY - 1) :]
        history.append([round(stated, 4), 1 if outcome else 0])
        calibration["history"] = history
        return round(brier, 6)

    def register_blindspot(self, state: CognitiveState, key: str, reason: str, now: float = 0.0) -> Dict[str, Any]:
        model = _model(state)
        entry = model["blindspots"].get(key) or {"reason": reason, "count": 0, "first_seen": float(now)}
        entry["count"] = int(entry.get("count", 0)) + 1
        entry["last_seen"] = float(now)
        entry["reason"] = reason
        model["blindspots"][key] = entry
        return dict(entry)

    def resolve_blindspot(self, state: CognitiveState, key: str) -> bool:
        return _model(state)["blindspots"].pop(key, None) is not None

    def record_verification(self, state: CognitiveState, caught: bool) -> None:
        """Count verification steps and how many of them caught a real problem."""
        verification = _model(state)["verification"]
        verification["run"] = int(verification["run"]) + 1
        verification["caught"] = int(verification["caught"]) + (1 if caught else 0)

    # -- blind-spot detection -----------------------------------------------
    def detect_blindspots(
        self,
        state: CognitiveState,
        *,
        min_samples: int = 4,
        gap: float = 0.25,
        now: float = 0.0,
    ) -> List[Dict[str, Any]]:
        """Register a blind spot for every skill the model is over- or under-confident about.

        Returns the blind spots found in this pass. Repeated detections only
        bump a counter, so the ledger of blind spots stays bounded by the
        number of capabilities.
        """
        found: List[Dict[str, Any]] = []
        for name, raw in _model(state)["skills"].items():
            skill = SkillEstimate.from_dict(raw)
            if skill.observations < min_samples:
                continue
            divergence = skill.expected_success - skill.actual_success
            if divergence > gap:
                kind = "overconfident"
                reason = (
                    f"expected {skill.expected_success:.0%} success on {name}, "
                    f"observed {skill.actual_success:.0%} over {skill.observations} tries"
                )
            elif -divergence > gap:
                kind = "underconfident"
                reason = (
                    f"underestimates {name}: expected {skill.expected_success:.0%}, "
                    f"observed {skill.actual_success:.0%} over {skill.observations} tries"
                )
            else:
                self.resolve_blindspot(state, f"overconfident:{name}")
                self.resolve_blindspot(state, f"underconfident:{name}")
                continue
            key = f"{kind}:{name}"
            entry = self.register_blindspot(state, key, reason, now)
            found.append({"key": key, "kind": kind, "capability": name, "divergence": round(divergence, 6), **entry})
        return found

    # -- calibration --------------------------------------------------------
    def calibration(self, state: CognitiveState) -> Dict[str, Any]:
        calibration = _model(state)["calibration"]
        n = int(calibration["n"])
        history = calibration["history"] or []
        curve: Dict[str, Any] = {}
        for stated, outcome in history[-_HISTORY:]:
            bucket = f"{int(stated * 5) * 20}-{int(stated * 5) * 20 + 20}%"
            slot = curve.setdefault(bucket, {"n": 0, "sum": 0})
            slot["n"] += 1
            slot["sum"] += outcome
        return {
            "n": n,
            "brier": round(float(calibration["brier_sum"]) / n, 6) if n else None,
            "overconfidence": round(float(calibration["overconfidence_sum"]) / n, 6) if n else None,
            "curve": {k: round(v["sum"] / v["n"], 4) for k, v in sorted(curve.items())},
        }

    # -- reading ------------------------------------------------------------
    def skills(self, state: CognitiveState) -> Dict[str, SkillEstimate]:
        return {name: SkillEstimate.from_dict(raw) for name, raw in _model(state)["skills"].items()}

    def blindspots(self, state: CognitiveState) -> Dict[str, Any]:
        return dict(_model(state)["blindspots"])

    def presence(self, state: CognitiveState) -> float:
        """``self_presence`` control variable: how well the system can currently predict itself.

        1 - calibration error (Brier) among skills it has actually used, or 0.5
        when it has no experience yet. It is a competence statistic.
        """
        skills = self.skills(state)
        used = [s for s in skills.values() if s.observations > 0]
        if not used:
            return 0.5
        return round(clamp(1.0 - sum(s.mean_error for s in used) / len(used)), 6)

    def snapshot(self, state: Optional[CognitiveState] = None) -> Dict[str, Any]:
        if state is None:
            raise ValueError("SelfModel.snapshot(state) needs the kernel state")
        model = _model(state)
        return {
            "skills": {k: dict(v) for k, v in model["skills"].items()},
            "tool_reliability": {k: dict(v) for k, v in model["tool_reliability"].items()},
            "blindspots": {k: dict(v) for k, v in model["blindspots"].items()},
            "calibration": self.calibration(state),
            "verification": dict(model["verification"]),
        }
