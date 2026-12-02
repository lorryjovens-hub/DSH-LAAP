"""Safe recursive self-modification: evaluate in a sandbox, commit on evidence."""

from laap_kernel.agi.evolution.safe_rsi import (
    LEVEL_ROOTS,
    PROTECTED_ROOTS,
    Candidate,
    EvolutionResult,
    MutationError,
    SafeRSI,
    Sandbox,
    apply_mutation,
    level_of,
    safety_check,
)

__all__ = [
    "LEVEL_ROOTS",
    "PROTECTED_ROOTS",
    "Candidate",
    "EvolutionResult",
    "MutationError",
    "SafeRSI",
    "Sandbox",
    "apply_mutation",
    "level_of",
    "safety_check",
]
