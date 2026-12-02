"""Data contracts exchanged between the engine, mutators and invariants.

This module is a leaf on purpose: both ``kernel/transition`` and
``kernel/invariants`` import from it, so it must import neither.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional

from laap_kernel.agi.kernel.projections import LedgerOp

if TYPE_CHECKING:  # import kept out of runtime so this module stays a leaf
    from laap_kernel.agi.kernel.state import CognitiveState

__all__ = ["Mutator", "StateDelta", "TransitionContext"]

AUTHORIZATION_LEVELS = ("none", "system", "user", "owner")


@dataclass
class StateDelta:
    """What a mutator reports back to the engine."""

    summary: str = ""
    evidence: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    writes: List[LedgerOp] = field(default_factory=list)
    verdict: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TransitionContext:
    """What the engine hands to a mutator besides the working state."""

    now: float = 0.0
    actor: str = "kernel"
    authorization: str = "system"


Mutator = Callable[["CognitiveState", TransitionContext], Optional[StateDelta]]
