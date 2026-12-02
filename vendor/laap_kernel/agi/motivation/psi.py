"""PSI-style motivation: needs, affect and their dynamics.

PSI (Dörner's theory) models motivation as a set of *needs* whose intensity
rises over time and falls when satisfied; the most urgent need selects the
behaviour. Here the six needs of the paper are intensities in the state vector
(``kernel/state.NEED_FIELDS``): 0 means satisfied, 1 means maximally urgent.

``PSIMotivation`` is a stateless operator: it reads and writes the vector on
the working copy inside a transition and returns a :class:`NeedState` snapshot
for reporting. The numbers are control parameters, not psychological
measurements.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Dict, Optional

from laap_kernel.agi.common import clamp
from laap_kernel.agi.kernel.state import NEED_FIELDS, CognitiveState

__all__ = ["NeedState", "PSIMotivation"]


@dataclass
class NeedState:
    """Report view of the six needs (same field names as the first version)."""

    certainty: float = 0.3
    competence: float = 0.3
    curiosity: float = 0.4
    relatedness: float = 0.2
    growth: float = 0.4
    maintenance: float = 0.2

    @classmethod
    def from_state(cls, state: CognitiveState) -> NeedState:
        return cls(**{name: state.vector.get(field) for name, field in NEED_FIELDS.items()})

    def to_dict(self) -> Dict[str, float]:
        return asdict(self)

    def dominant(self) -> str:
        return max(self.to_dict(), key=lambda k: self.to_dict()[k])


class PSIMotivation:
    def __init__(
        self,
        *,
        base_growth: Optional[Dict[str, float]] = None,
        error_gain: float = 0.15,
        satisfaction_gain: float = 0.10,
    ) -> None:
        # How fast each need builds up per tick when nothing satisfies it.
        self.base_growth = {
            "certainty": 0.004,
            "competence": 0.003,
            "curiosity": 0.005,
            "relatedness": 0.004,
            "growth": 0.003,
            "maintenance": 0.002,
        }
        self.base_growth.update(base_growth or {})
        self.error_gain = float(error_gain)
        self.satisfaction_gain = float(satisfaction_gain)

    # -- one tick (inside a transition) -------------------------------------
    def update(
        self,
        state: CognitiveState,
        *,
        satisfaction: Optional[Dict[str, float]] = None,
        prediction_error: Optional[float] = None,
        success: Optional[bool] = None,
        social: bool = False,
        self_initiated: Optional[float] = None,
        ticks: float = 1.0,
    ) -> NeedState:
        """Advance needs and affect by ``ticks`` and apply the events of this tick.

        ``prediction_error`` raises the certainty and curiosity needs (something
        was not understood); ``success``/``failure`` lowers or raises the
        competence need; ``social`` lowers the relatedness need (a user took
        part); ``self_initiated`` (share of own initiatives) moves ``autonomy``.
        """
        gain = self.satisfaction_gain
        for name, field_name in NEED_FIELDS.items():
            value = state.vector.get(field_name) + self.base_growth.get(name, 0.003) * max(float(ticks), 0.0)
            if satisfaction and name in satisfaction:
                value -= gain * 2.0 * clamp(float(satisfaction[name]))
            if name in ("certainty", "curiosity") and prediction_error is not None:
                weight = 1.0 if name == "certainty" else 0.5
                value += self.error_gain * weight * clamp(float(prediction_error))
            if success is True and name in ("competence", "growth"):
                value -= gain * (1.0 if name == "competence" else 0.5)
            if success is False and name == "competence":
                value += gain * 0.5
            if social and name == "relatedness":
                value -= gain
            state.vector.set(field_name, value)

        # Affect: valence is 0..1 with 0.5 neutral; it drifts back to neutral.
        valence = state.vector.valence + (0.5 - state.vector.valence) * 0.05
        if success is True:
            valence += 0.08
        elif success is False:
            valence -= 0.12
        state.vector.valence = valence

        if prediction_error is not None:
            error = clamp(float(prediction_error))
            state.vector.uncertainty = 0.7 * state.vector.uncertainty + 0.3 * error
            state.vector.prediction_error = error
            state.vector.arousal = 0.6 * state.vector.arousal + 0.4 * clamp(
                0.3 + 0.5 * max(error, state.vector.uncertainty)
            )
        if self_initiated is not None:
            state.vector.autonomy = state.vector.autonomy + 0.2 * (clamp(float(self_initiated)) - state.vector.autonomy)
        return NeedState.from_state(state)

    # -- reporting ----------------------------------------------------------
    def snapshot(self, state: CognitiveState) -> Dict[str, float]:
        return NeedState.from_state(state).to_dict()
