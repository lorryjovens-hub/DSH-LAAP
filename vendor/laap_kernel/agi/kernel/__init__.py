"""LAAP Cognitive Kernel.

A persistent cognitive runtime built on one rule: nothing changes without an
event. The package is organised as a kernel (state, transition gate, event
sourcing, invariants) surrounded by stateless operators.

Importing this package is cheap: only the leaf modules are loaded eagerly and
:class:`CognitiveKernel` is imported on first use, so domain packages may import
``laap_kernel.agi.kernel.<module>`` without an import cycle.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from laap_kernel.agi.kernel.attention import AttentionSelector
from laap_kernel.agi.kernel.contracts import StateDelta, TransitionContext
from laap_kernel.agi.kernel.events import CognitiveEvent, EventRecord, EventType
from laap_kernel.agi.kernel.invariants import (
    AuthorizationInvariant,
    EventAppendInvariant,
    GoalInvariant,
    IdentityInvariant,
    Invariant,
    InvariantSet,
    SafetyInvariant,
)
from laap_kernel.agi.kernel.projections import Ledger, LedgerOp, Projections
from laap_kernel.agi.kernel.state import (
    NEED_FIELDS,
    ActionContext,
    CognitiveState,
    GoalRef,
    StateVector,
    canonical_base,
)
from laap_kernel.agi.kernel.store import CheckpointStore, EventStore, VerifyResult
from laap_kernel.agi.kernel.transition import TransitionEngine, reject
from laap_kernel.agi.version import KERNEL_VERSION

__all__ = [
    "KERNEL_VERSION",
    "NEED_FIELDS",
    "ActionContext",
    "ActionResult",
    "AttentionEngine",
    "AttentionSelector",
    "AuthorizationInvariant",
    "CheckpointStore",
    "CognitiveEvent",
    "CognitiveKernel",
    "CognitiveState",
    "EventAppendInvariant",
    "EventRecord",
    "EventStore",
    "EventType",
    "GlobalWorkspace",
    "GoalInvariant",
    "GoalRef",
    "IdentityInvariant",
    "Invariant",
    "InvariantSet",
    "Ledger",
    "LedgerOp",
    "PredictionEngine",
    "Projections",
    "SafetyInvariant",
    "StateDelta",
    "StateVector",
    "TransitionContext",
    "TransitionEngine",
    "TransitionResult",
    "VerifyResult",
    "canonical_base",
    "reject",
]

_LAZY = {
    "ActionResult": ("laap_kernel.agi.kernel.core", "ActionResult"),
    "CognitiveKernel": ("laap_kernel.agi.kernel.core", "CognitiveKernel"),
    "GlobalWorkspace": ("laap_kernel.agi.kernel.workspace", "WorkingMemory"),
    "PredictionEngine": ("laap_kernel.agi.kernel.prediction", "WorldPredictor"),
}

#: Names kept from the first version of the package.
AttentionEngine = AttentionSelector
TransitionResult = EventRecord


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute = _LAZY[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    import importlib

    value = getattr(importlib.import_module(module_name), attribute)
    globals()[name] = value
    return value


def __dir__() -> list:
    return sorted(__all__)


if TYPE_CHECKING:  # pragma: no cover - static analysis only
    from laap_kernel.agi.kernel.core import ActionResult, CognitiveKernel
    from laap_kernel.agi.kernel.prediction import WorldPredictor as PredictionEngine
    from laap_kernel.agi.kernel.workspace import WorkingMemory as GlobalWorkspace
