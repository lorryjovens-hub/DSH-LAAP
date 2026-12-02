"""Forward model: predict the outcome of an action, then score the error.

The model is deliberately simple and auditable: per capability it keeps the
success rate, the mean prediction error and a bounded window of recent numeric
outcomes, all inside ``state.world_state`` (so it is replayed like everything
else). A host can register a richer predictor; this one is the fallback that
always exists.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from laap_kernel.agi.common import clamp
from laap_kernel.agi.kernel.state import CognitiveState

__all__ = ["Prediction", "WorldPredictor"]

MODEL_KEY = "model"


@dataclass
class Prediction:
    """What the system expects before acting."""

    target: str
    expected: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 0.0
    basis: str = "none"
    made_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target,
            "expected": dict(self.expected),
            "confidence": self.confidence,
            "basis": self.basis,
            "made_at": self.made_at,
        }


def _numeric_means(outcomes: List[Dict[str, Any]]) -> Dict[str, float]:
    sums: Dict[str, float] = {}
    counts: Dict[str, int] = {}
    for outcome in outcomes:
        effects = outcome.get("effects") or {}
        if not isinstance(effects, dict):
            continue
        for key, value in effects.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            sums[key] = sums.get(key, 0.0) + float(value)
            counts[key] = counts.get(key, 0) + 1
    return {key: sums[key] / counts[key] for key in counts}


class WorldPredictor:
    def __init__(self, window: int = 64, min_confidence: float = 0.05) -> None:
        self.window = max(int(window), 1)
        self.min_confidence = clamp(min_confidence)

    # -- model access -------------------------------------------------------
    def _model(self, state: CognitiveState) -> Dict[str, Any]:
        world = state.world_state.setdefault(MODEL_KEY, {})
        world.setdefault("capabilities", {})
        world.setdefault("confidence", 0.0)
        return world

    def init(self, state: CognitiveState) -> None:
        """Create the experience-table schema on a fresh state (genesis only).

        Reads of the *live* state (``stats`` outside a transition) rely on the
        schema already existing: they must never have to create a key, because
        that would change the state outside a transition.
        """
        self._model(state)

    def stats(self, state: CognitiveState, capability: str) -> Dict[str, Any]:
        model = state.world_state.get(MODEL_KEY) or {}
        return dict((model.get("capabilities") or {}).get(capability, {}))

    def trust(self, state: CognitiveState, capability: str) -> Optional[float]:
        """How much the kernel's own experience expects ``capability`` to succeed.

        Laplace-smoothed success rate, so that one lucky or unlucky try does not
        read as certainty: 0 of 1 → 0.33, 1 of 1 → 0.67, 3 of 3 → 0.80. ``None``
        when the capability has never been tried (no claim is made then).
        """
        stats = self.stats(state, capability)
        samples = int(stats.get("samples", 0))
        if not samples:
            return None
        return round((int(stats.get("successes", 0)) + 1.0) / (samples + 2.0), 6)

    # -- predict ------------------------------------------------------------
    def predict(self, state: CognitiveState, action: Any, now: float) -> Prediction:
        """Predict the effects of ``action``.

        ``action`` needs ``capability``, ``arguments`` and ``expected_effects``
        attributes (``embodiment.Action`` or ``kernel.state.ActionContext``).
        """
        stats = self.stats(state, str(action.capability))
        samples = int(stats.get("samples", 0))
        outcomes = stats.get("outcomes") or []
        expected: Dict[str, Any] = {}
        if stats:
            expected["success"] = float(stats.get("success_rate", 0.0))
            expected.update(_numeric_means([o for o in outcomes if o.get("success")]))
        basis = "history" if samples else "none"
        if not samples:
            # No experience: fall back to the caller's declared expectations at low confidence.
            expected.update(dict(getattr(action, "expected_effects", {}) or {}))
            basis = "declared" if expected else "none"
            confidence = self.min_confidence
        else:
            reliability = 1.0 - float(stats.get("mean_error", 1.0))
            size_factor = samples / (samples + 4.0)
            confidence = clamp(float(stats.get("success_rate", 0.0)) * reliability * size_factor)
        return Prediction(
            target=str(getattr(action, "capability", "")),
            expected=expected,
            confidence=round(confidence, 6),
            basis=basis,
            made_at=now,
        )

    # -- score --------------------------------------------------------------
    def score(self, prediction: Prediction, observation: Any) -> float:
        """Normalized prediction error in [0, 1] (0 = predicted exactly)."""
        expected = prediction.expected
        observed = getattr(observation, "data", {}) or {}
        if not isinstance(observed, dict):
            observed = {}
        success = bool(getattr(observation, "success", False))
        errors: List[float] = []
        if "success" in expected:
            errors.append(abs(float(expected["success"]) - (1.0 if success else 0.0)))
        for key, value in expected.items():
            if key == "success" or not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            if key not in observed or not isinstance(observed[key], (int, float)) or isinstance(observed[key], bool):
                errors.append(1.0)  # expected an effect that was not observable
                continue
            scale = max(abs(float(value)), abs(float(observed[key])), 1.0)
            errors.append(min(1.0, abs(float(value) - float(observed[key])) / scale))
        if not errors:
            return 0.15 if success else 0.9
        return round(clamp(sum(errors) / len(errors)), 6)

    # -- learn (called inside the observe transition) -----------------------
    def learn(
        self,
        state: CognitiveState,
        capability: str,
        success: bool,
        error: float,
        effects: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Fold one outcome into the capability statistics."""
        model = self._model(state)
        stats = model["capabilities"].setdefault(
            capability, {"samples": 0, "successes": 0, "success_rate": 0.0, "mean_error": 1.0, "outcomes": []}
        )
        stats["samples"] = int(stats.get("samples", 0)) + 1
        stats["successes"] = int(stats.get("successes", 0)) + (1 if success else 0)
        stats["success_rate"] = round(stats["successes"] / stats["samples"], 6)
        # Exponentially weighted mean error: recent behaviour matters more.
        previous = float(stats.get("mean_error", 1.0))
        stats["mean_error"] = (
            round(0.9 * previous + 0.1 * clamp(error), 6) if stats["samples"] > 1 else round(clamp(error), 6)
        )
        outcomes = stats.setdefault("outcomes", [])
        numeric = {
            key: value
            for key, value in (effects or {}).items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        }
        outcomes.append({"success": bool(success), "error": round(clamp(error), 6), "effects": numeric})
        stats["outcomes"] = outcomes[-self.window :]
        # World confidence tracks how well the system predicts its body overall.
        samples = [int(s.get("samples", 0)) for s in model["capabilities"].values()]
        errors = [float(s.get("mean_error", 1.0)) for s in model["capabilities"].values()]
        total = sum(samples) or 1
        weighted = sum(e * s for e, s in zip(errors, samples)) / total
        model["confidence"] = round(clamp(1.0 - weighted), 6)
        return stats
