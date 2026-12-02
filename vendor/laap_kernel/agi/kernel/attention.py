"""Attention: what gets into the small working-memory buffer.

Two signals are combined, as in the paper's "attention as bottleneck" argument:

* **bottom-up salience** -- novelty with respect to what is already in working
  memory and in recalled context, plus the raw intensity of the stimulus;
* **top-down relevance** -- overlap with the active goal.

Both are cheap lexical estimates (see ``common.tokenize``). They are control
signals for a capacity-limited buffer, not a model of human attention.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from laap_kernel.agi.common import jaccard, tokenize
from laap_kernel.agi.kernel.state import CognitiveState

__all__ = ["AttentionSelector"]


def _tokens_of(item: Dict[str, Any]) -> Set[str]:
    content = item.get("content", {})
    explicit = content.get("tokens")
    if explicit:
        return set(explicit)
    return set(tokenize(str(content.get("text", ""))))


class AttentionSelector:
    def __init__(
        self,
        novelty_weight: float = 0.35,
        goal_weight: float = 0.45,
        intensity_weight: float = 0.20,
    ) -> None:
        total = novelty_weight + goal_weight + intensity_weight
        if total <= 0:
            raise ValueError("attention weights must not all be zero")
        self.novelty_weight = novelty_weight / total
        self.goal_weight = goal_weight / total
        self.intensity_weight = intensity_weight / total

    def novelty(self, item: Dict[str, Any], known: Iterable[Set[str]]) -> float:
        tokens = _tokens_of(item)
        if not tokens:
            return 0.0
        overlap = max((jaccard(tokens, other) for other in known), default=0.0)
        return 1.0 - overlap

    def goal_relevance(self, item: Dict[str, Any], state: CognitiveState) -> float:
        goal = state.goal()
        if not goal:
            return 0.0
        return jaccard(_tokens_of(item), tokenize(str(goal.get("description", ""))))

    def _resolve(self, weights: Optional[Dict[str, float]]) -> Tuple[float, float, float]:
        """Weights to use: the configured ones, or an override from the strategy parameters."""
        if not weights:
            return self.novelty_weight, self.goal_weight, self.intensity_weight
        novelty = float(weights.get("novelty_weight", self.novelty_weight))
        goal = float(weights.get("goal_weight", self.goal_weight))
        intensity = float(weights.get("intensity_weight", self.intensity_weight))
        total = novelty + goal + intensity
        if total <= 0:
            return self.novelty_weight, self.goal_weight, self.intensity_weight
        return novelty / total, goal / total, intensity / total

    def score(
        self,
        item: Dict[str, Any],
        state: CognitiveState,
        known: Optional[Iterable[Set[str]]] = None,
        weights: Optional[Dict[str, float]] = None,
    ) -> float:
        """Attention score in [0, 1]."""
        if known is None:
            known = [_tokens_of(existing) for existing in state.workspace]
            known += [set(m.get("tokens", [])) for m in state.memory_context]
        novelty_w, goal_w, intensity_w = self._resolve(weights)
        intensity = float(item.get("content", {}).get("intensity", 0.5))
        return min(
            1.0,
            novelty_w * self.novelty(item, known) + goal_w * self.goal_relevance(item, state) + intensity_w * intensity,
        )

    def rank(
        self,
        candidates: List[Dict[str, Any]],
        state: CognitiveState,
        top_k: int = 3,
        weights: Optional[Dict[str, float]] = None,
    ) -> List[Dict[str, Any]]:
        """Rank candidates; ties keep their original order."""
        ranked = sorted(
            ((self.score(item, state, weights=weights), index, item) for index, item in enumerate(candidates)),
            key=lambda triple: (-triple[0], triple[1]),
        )
        return [item for _, _, item in ranked[: max(int(top_k), 0)]]
