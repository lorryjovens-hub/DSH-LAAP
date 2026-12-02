"""Metacognition: the kernel's estimate of how well it is doing, and what it
changes about its own behaviour because of that estimate.

A reflection that only writes a note is what the paper calls the *reflection
illusion*. Here a reflection always ends in one of two honest outcomes:

* **intervention** -- recent failures, prediction errors or a miscalibrated
  self-model raise ``verification_level`` and ``confirmation_bias`` and lower
  ``risk_appetite``; sustained calm lowers them again;
* **hold** -- nothing crossed a threshold; the report says so explicitly
  (``changed: False``) and no strategy value moves.

The strategy lives in ``state.meta_state["strategy"]`` and is *read* where
behaviour is decided: ``SafetyKernel`` (effective confirmation threshold and
risk appetite), ``DecisionPolicy`` (verification of low-confidence actions),
``KernelPlanner`` (verification steps) and ``RecoveryPolicy`` callers.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

from laap_kernel.agi.common import clamp
from laap_kernel.agi.kernel.state import CognitiveState

__all__ = [
    "PARAM_BOUNDS",
    "STRATEGY_BOUNDS",
    "Metacognition",
    "default_params",
    "default_strategy",
    "param",
    "strategy_params",
]

#: Bounds of the metacognitive strategy. Values outside are programming errors.
STRATEGY_BOUNDS: Dict[str, Tuple[float, float]] = {
    "verification_level": (0, 2),
    "confirmation_bias": (0.0, 0.2),
    "risk_appetite": (0.5, 1.0),
}

#: Defaults and bounds of the tunable cognitive parameters (RSI level 1 acts here).
PARAM_DEFAULTS: Dict[str, Dict[str, float]] = {
    "attention": {"novelty_weight": 0.35, "goal_weight": 0.45, "intensity_weight": 0.20},
    "recall": {"lexical": 0.55, "salience": 0.15, "importance": 0.15, "trust": 0.15},
    "psi": {"error_gain": 0.15, "satisfaction_gain": 0.10},
}
PARAM_BOUNDS: Dict[str, Tuple[float, float]] = {
    "attention.novelty_weight": (0.0, 1.0),
    "attention.goal_weight": (0.0, 1.0),
    "attention.intensity_weight": (0.0, 1.0),
    "recall.lexical": (0.0, 1.0),
    "recall.salience": (0.0, 1.0),
    "recall.importance": (0.0, 1.0),
    "recall.trust": (0.0, 1.0),
    "psi.error_gain": (0.0, 1.0),
    "psi.satisfaction_gain": (0.0, 1.0),
}


def default_strategy(now: float = 0.0) -> Dict[str, Any]:
    return {
        "verification_level": 0,
        "confirmation_bias": 0.0,
        "risk_appetite": 1.0,
        "updated_at": float(now),
        "reason": "initial",
    }


def default_params() -> Dict[str, Dict[str, float]]:
    return {group: dict(values) for group, values in PARAM_DEFAULTS.items()}


def strategy_params(state: CognitiveState) -> Dict[str, Dict[str, float]]:
    """Stored strategy parameters, with defaults for anything missing."""
    stored = state.meta_state.get("strategy_params") or {}
    out = default_params()
    for group, values in stored.items():
        if group in out and isinstance(values, dict):
            out[group].update({k: float(v) for k, v in values.items() if k in out[group]})
    return out


def param(state: CognitiveState, group: str, name: str) -> float:
    return float(strategy_params(state)[group][name])


class Metacognition:
    def __init__(
        self,
        *,
        failure_threshold: float = 0.35,
        error_threshold: float = 0.45,
        brier_threshold: float = 0.25,
        bias_step: float = 0.05,
        max_bias: float = 0.2,
        appetite_step: float = 0.1,
        min_appetite: float = 0.5,
        max_level: int = 2,
        min_window: int = 4,
    ) -> None:
        self.failure_threshold = float(failure_threshold)
        self.error_threshold = float(error_threshold)
        self.brier_threshold = float(brier_threshold)
        self.bias_step = float(bias_step)
        self.max_bias = float(max_bias)
        self.appetite_step = float(appetite_step)
        self.min_appetite = float(min_appetite)
        self.max_level = int(max_level)
        self.min_window = max(int(min_window), 1)

    # -- assessment ----------------------------------------------------------
    @staticmethod
    def window(state: CognitiveState) -> List[Dict[str, Any]]:
        return [dict(entry) for entry in (state.meta_state.get("recent_actions") or []) if not entry.get("blocked")]

    def assess(self, window: List[Dict[str, Any]], calibration: Dict[str, Any]) -> Dict[str, Any]:
        count = len(window)
        successes = sum(1 for entry in window if entry.get("success"))
        errors = [float(entry.get("error", 0.0)) for entry in window]
        return {
            "window": count,
            "success_rate": round(successes / count, 6) if count else None,
            "failure_rate": round(1.0 - successes / count, 6) if count else None,
            "mean_prediction_error": round(sum(errors) / count, 6) if count else None,
            "brier": calibration.get("brier"),
            "overconfidence": calibration.get("overconfidence"),
        }

    # -- reflection (pure: reads the state, returns the next strategy) ---------
    def reflect(
        self,
        state: CognitiveState,
        *,
        now: float,
        reason: str,
        blindspots: List[Dict[str, Any]],
        calibration: Dict[str, Any],
    ) -> Dict[str, Any]:
        window = self.window(state)
        metrics = self.assess(window, calibration)
        before = {**default_strategy(now), **(state.meta_state.get("strategy") or {})}
        after = dict(before)
        interventions: List[Dict[str, Any]] = []
        calm = int(state.meta_state.get("calm_ticks", 0))

        def shift(field: str, delta: float, because: str, label: str) -> None:
            low, high = STRATEGY_BOUNDS[field]
            old = float(after.get(field, default_strategy()[field]))
            new = round(clamp(old + delta, low, high), 4)
            if field == "verification_level":
                new = int(new)
            if new != old:
                after[field] = new
                interventions.append({"type": label, "field": field, "from": old, "to": new, "because": because})

        enough = len(window) >= self.min_window
        failure_rate = metrics["failure_rate"] or 0.0
        mean_error = metrics["mean_prediction_error"] or 0.0
        brier = metrics["brier"]
        brier_bad = brier is not None and int(calibration.get("n") or 0) >= 8 and brier > self.brier_threshold
        overconfident = [spot for spot in blindspots if spot.get("kind") == "overconfident"]

        if enough and (failure_rate > self.failure_threshold or mean_error > self.error_threshold):
            why = f"failure rate {failure_rate:.0%} / mean prediction error {mean_error:.2f} over {len(window)} actions"
        elif brier_bad:
            why = f"self-model is miscalibrated (Brier {brier:.3f})"
        elif overconfident:
            why = "self-model is overconfident about " + ", ".join(spot["capability"] for spot in overconfident[:3])
        else:
            why = ""

        if why:
            calm = 0
            shift("verification_level", +1, why, "raise_verification")
            shift("confirmation_bias", self.bias_step, why, "require_more_confirmations")
            shift("risk_appetite", -self.appetite_step, why, "reduce_risk_appetite")
        elif (
            enough
            and failure_rate <= self.failure_threshold / 2
            and mean_error <= self.error_threshold / 2
            and (brier is None or brier <= self.brier_threshold / 2)
        ):
            calm += 1
            if calm >= 2:  # hysteresis: relax only after two calm reflections in a row
                shift("verification_level", -1, "two calm reflections in a row", "lower_verification")
                shift(
                    "confirmation_bias", -self.bias_step, "two calm reflections in a row", "require_fewer_confirmations"
                )
                shift("risk_appetite", self.appetite_step / 2, "two calm reflections in a row", "raise_risk_appetite")
        else:
            calm = 0

        after["updated_at"] = float(now)
        after["reason"] = why or "hold"
        return {
            "reason": reason,
            "at": float(now),
            **metrics,
            "blindspots": [spot.get("key") for spot in blindspots],
            "interventions": interventions,
            "changed": bool(interventions),
            "calm_ticks": calm,
            "strategy_before": before,
            "strategy_after": after,
        }
