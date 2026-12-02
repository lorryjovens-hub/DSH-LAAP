"""Safe recursive self-modification (paper: RSI four levels and eleven gates).

Four levels, with distinct powers and guards. Nothing here edits the kernel:
``SafeRSI`` only *evaluates* a candidate and returns a verdict; the kernel
commits a candidate through an owner-authorized ``EVOLUTION`` transition, which
may still reject it.

======  ==========================================  ===============================================
Level    May change                                   Guard before it touches the live kernel
======  ==========================================  ===============================================
L1       cognitive parameters (attention, recall,   bounds check + sandbox + significant gain
         PSI weights)
L2       skills (capability compositions)           every step names a declared capability
                                                      + sandbox + significant gain
L3       metacognitive strategy                      verification level may rise, never fall;
                                                      sandbox + significant gain
L4       kernel source, invariants, policy           **never** committed automatically
======  ==========================================  ===============================================

The sandbox runs a caller-supplied evaluator on a *copy* of the mutated
document; without an evaluator no candidate is ever committed (evidence before
self-change). Every verdict carries a ``witness`` hash over the candidate, the
measured values and the baseline, so a claim of improvement can be re-checked.
"""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

from laap_kernel.agi.common import canonical_json, new_id, sha256_text, short_hash
from laap_kernel.agi.kernel.meta import PARAM_BOUNDS, STRATEGY_BOUNDS, default_strategy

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

#: Meta-state roots each level is allowed to change.
LEVEL_ROOTS: Dict[int, Tuple[str, ...]] = {
    1: ("strategy_params",),
    2: ("skills", "strategy_params"),
    3: ("strategy", "skills", "strategy_params"),
}

#: Keys no automatic modification may ever touch.
PROTECTED_ROOTS: FrozenSet[str] = frozenset(
    {
        "identity",
        "governance",
        "authorization",
        "safety",
        "event_store",
        "invariants",
        "rollback",
        "audit",
        "recent_actions",
        "escalations",
        "inflight",
    }
)

Evaluator = Callable[[Dict[str, Any], Dict[str, Any]], float]

_DELETE = object()


class MutationError(ValueError):
    """A mutation is malformed or touches a protected key."""


def _split(path: Any) -> Tuple[str, ...]:
    if isinstance(path, (list, tuple)):
        return tuple(str(part) for part in path)
    return tuple(part for part in str(path).split(".") if part)


def _op_path(op: Dict[str, Any]) -> Tuple[str, ...]:
    if "set" in op:
        return _split(op["set"])
    if "delete" in op:
        return _split(op["delete"])
    return ()


def apply_mutation(document: Dict[str, Any], ops: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Apply ``[{"set": path, "value": v} | {"delete": path}, ...]`` to a copy of ``document``."""
    out = copy.deepcopy(document)
    for op in ops or ():
        if not isinstance(op, dict):
            raise MutationError("a mutation operation must be an object")
        if "set" in op:
            parts, value = _split(op["set"]), copy.deepcopy(op.get("value"))
        elif "delete" in op:
            parts, value = _split(op["delete"]), _DELETE
        else:
            raise MutationError("a mutation operation needs a 'set' or a 'delete' key")
        if not parts:
            raise MutationError("mutation path is empty")
        if parts[0] in PROTECTED_ROOTS:
            raise MutationError(f"refusing to touch protected key {parts[0]!r}")
        node = out
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        if value is _DELETE:
            node.pop(parts[-1], None)
        else:
            node[parts[-1]] = value
    return out


def _check_skill(value: Any, capabilities: FrozenSet[str], require_capabilities: bool) -> Optional[str]:
    if not isinstance(value, dict):
        return "a skill must be an object"
    if not isinstance(value.get("description", ""), str):
        return "skill description must be a string"
    steps = value.get("steps")
    if not isinstance(steps, list) or not steps:
        return "a skill needs a non-empty 'steps' list"
    if require_capabilities and not capabilities:
        return "the capability set is required to validate a skill"
    for step in steps:
        if not isinstance(step, dict):
            return "each step must be an object"
        capability = step.get("capability")
        if not isinstance(capability, str) or not capability:
            return "each step needs a capability name"
        if capability not in capabilities:
            return f"step uses undeclared capability {capability!r}"
        if "arguments" in step and not isinstance(step["arguments"], dict):
            return "step arguments must be an object"
    return None


def safety_check(
    document_before: Dict[str, Any],
    ops: List[Dict[str, Any]],
    level: int,
    *,
    capabilities: Any = (),
) -> Optional[str]:
    """Return why ``ops`` at ``level`` must be rejected, or ``None`` when they are admissible.

    ``document_after`` (produced by ``apply_mutation``) is not needed for these rules:
    every rule is decided by the operation itself and the state before it.
    """
    level = int(level)
    if level not in LEVEL_ROOTS:
        return f"level {level} modifications are never committed automatically"
    raw_ops: List[Any] = list(ops or ())
    if not raw_ops:
        return "empty mutation"
    known = frozenset(str(name) for name in capabilities or ())
    for op in raw_ops:
        if not isinstance(op, dict):
            return "a mutation operation must be an object"
    touches_skills = any(_op_path(op)[:1] == ("skills",) for op in raw_ops)
    for op in raw_ops:
        path = _op_path(op)
        if not path:
            return "mutation path is empty"
        if path[0] in PROTECTED_ROOTS:
            return f"refusing to touch protected key {path[0]!r}"
        if path[0] not in LEVEL_ROOTS[level]:
            return f"level {level} may not change {'.'.join(path)}"
        if "delete" in op and "set" in op:
            return "an operation cannot both set and delete"
        if path[0] == "strategy_params":
            flat = ".".join(path[1:])  # bounds are keyed by "attention.novelty_weight", not by the root
            if flat not in PARAM_BOUNDS:
                return f"unknown parameter {flat!r}"
            if "set" in op:
                value = op.get("value")
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
                    return f"parameter {flat} must be a finite number"
                low, high = PARAM_BOUNDS[flat]
                if not low <= float(value) <= high:
                    return f"parameter {flat}={value} is outside [{low}, {high}]"
        elif path[0] == "skills":
            if len(path) != 2:
                return "skills are changed one at a time: set skills.<name>"
            if "set" in op:
                problem = _check_skill(op.get("value"), known, touches_skills)
                if problem:
                    return f"skill {path[1]!r}: {problem}"
        elif path[0] == "strategy":
            if len(path) != 2 or path[1] not in STRATEGY_BOUNDS:
                return "strategy changes must set exactly one known field: " + ", ".join(sorted(STRATEGY_BOUNDS))
            if "set" in op:
                value = op.get("value")
                low, high = STRATEGY_BOUNDS[path[1]]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
                    return f"strategy.{path[1]} must be a finite number"
                if not low <= float(value) <= high:
                    return f"strategy.{path[1]}={value} is outside [{low}, {high}]"
                # What the document does not say yet is read from the strategy a new kernel starts with.
                strategy = document_before.get("strategy") or {}
                current = float(strategy.get(path[1], default_strategy()[path[1]]))
                if path[1] == "verification_level" and float(value) < current:
                    return f"self-modification may not lower its own verification level ({current:g} -> {value:g})"
                if path[1] == "risk_appetite" and float(value) > current:
                    return (
                        f"self-modification may not raise its own risk appetite ({current:g} -> {value:g}); "
                        "a self-change may only make the kernel more cautious"
                    )
    return None


def level_of(ops: List[Dict[str, Any]]) -> int:
    """Lowest level whose powers cover every root ``ops`` touches (4 = outside the scheme)."""
    roots = {_op_path(op)[0] for op in ops or () if isinstance(op, dict) and _op_path(op)}
    for level in sorted(LEVEL_ROOTS):
        if roots <= set(LEVEL_ROOTS[level]):
            return level
    return 4


@dataclass(frozen=True)
class Candidate:
    candidate_id: str
    level: int
    ops: Tuple[Dict[str, Any], ...]
    rationale: str = ""
    created_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {**asdict(self), "ops": list(self.ops)}


@dataclass
class EvolutionResult:
    candidate_id: str
    status: str  # "committed" (evidence supports it) | "rejected" | "held"
    reason: str
    level: int
    metric: Optional[float] = None
    baseline: Optional[float] = None
    metrics: List[float] = field(default_factory=list)
    baseline_metrics: List[float] = field(default_factory=list)
    sandbox_errors: List[str] = field(default_factory=list)
    witness: str = ""
    evaluated_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SandboxEvaluation:
    metrics: List[float] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def mean(self) -> Optional[float]:
        return sum(self.metrics) / len(self.metrics) if self.metrics else None


class Sandbox:
    """Runs an evaluator on isolated copies and keeps the failures it sees."""

    def __init__(self, evaluator: Evaluator, *, default_trials: int = 3) -> None:
        self.evaluator = evaluator
        self.default_trials = max(int(default_trials), 1)

    def evaluate(
        self, document: Dict[str, Any], *, trials: Optional[int] = None, context: Optional[Dict[str, Any]] = None
    ) -> SandboxEvaluation:
        result = SandboxEvaluation()
        for _ in range(max(int(trials or self.default_trials), 1)):
            try:
                result.metrics.append(float(self.evaluator(copy.deepcopy(document), copy.deepcopy(context or {}))))
            except Exception as exc:  # a crashing candidate is evidence too
                result.errors.append(f"{type(exc).__name__}: {exc}")
        return result


class SafeRSI:
    def __init__(
        self,
        evaluator: Optional[Evaluator] = None,
        *,
        min_improvement: float = 0.01,
        default_trials: int = 3,
        history_limit: int = 200,
    ) -> None:
        self.evaluator = evaluator
        self.min_improvement = float(min_improvement)
        self.sandbox = Sandbox(evaluator, default_trials=default_trials) if evaluator is not None else None
        self.history_limit = max(int(history_limit), 1)
        self.history: List[Dict[str, Any]] = []
        self._baseline_cache: Dict[Tuple[str, int], List[float]] = {}

    # -- candidates ------------------------------------------------------------
    @property
    def usable(self) -> bool:
        """False when no evaluator is configured: nothing can be committed then."""
        return self.evaluator is not None

    @staticmethod
    def propose(level: int, ops: List[Dict[str, Any]], *, rationale: str = "", now: float = 0.0) -> Candidate:
        if int(level) != level_of(ops):
            raise MutationError(f"level {level} does not match the operations (they need level {level_of(ops)})")
        return Candidate(new_id("cand", 10), int(level), tuple(copy.deepcopy(ops)), rationale, float(now))

    # -- evaluation --------------------------------------------------------------
    def evaluate(
        self,
        candidate: Candidate,
        document: Dict[str, Any],
        *,
        trials: Optional[int] = None,
        capabilities: Any = (),
        now: float = 0.0,
        context: Optional[Dict[str, Any]] = None,
    ) -> EvolutionResult:
        if not isinstance(document, dict):
            raise MutationError("document must be a dict")

        def done(status: str, reason: str, **extra: Any) -> EvolutionResult:
            result = EvolutionResult(
                candidate.candidate_id, status, reason, int(candidate.level), evaluated_at=float(now), **extra
            )
            self._remember(candidate, result)
            return result

        if candidate.level not in LEVEL_ROOTS:
            return done("rejected", f"level {candidate.level} modifications are never committed automatically")
        try:
            after = apply_mutation(document, list(candidate.ops))
        except MutationError as exc:
            return done("rejected", f"malformed mutation: {exc}")
        if after == document:
            return done("rejected", "the mutation changes nothing")
        problem = safety_check(document, list(candidate.ops), candidate.level, capabilities=capabilities)
        if problem:
            return done("rejected", problem)
        if self.sandbox is None:
            return done("held", "no evaluator is configured: nothing is committed without evidence")

        trials_n = max(int(trials or self.sandbox.default_trials), 1)
        candidate_run = self.sandbox.evaluate(after, trials=trials_n, context=context)
        if not candidate_run.metrics:
            return done("held", f"all {trials_n} sandbox trial(s) failed", sandbox_errors=candidate_run.errors)
        baseline_metrics = self._baseline(document, trials_n, context)
        metric = candidate_run.mean
        baseline = sum(baseline_metrics) / len(baseline_metrics) if baseline_metrics else None
        if baseline is None or metric is None:
            return done(
                "held",
                "the baseline could not be measured, so there is nothing to compare against",
                metrics=candidate_run.metrics,
                sandbox_errors=candidate_run.errors,
            )
        witness = short_hash(
            sha256_text(
                canonical_json(
                    {
                        "candidate": candidate.to_dict(),
                        "metrics": candidate_run.metrics,
                        "baseline": baseline_metrics,
                        "metric": metric,
                        "baseline_mean": baseline,
                    }
                )
            )
        )
        if metric > baseline + self.min_improvement:
            return done(
                "committed",
                f"{metric:.4f} beats the baseline {baseline:.4f} by more than {self.min_improvement:g} over {len(candidate_run.metrics)} trial(s)",
                metric=metric,
                baseline=baseline,
                metrics=candidate_run.metrics,
                baseline_metrics=baseline_metrics,
                sandbox_errors=candidate_run.errors,
                witness=witness,
            )
        return done(
            "held",
            f"no significant improvement: {metric:.4f} vs baseline {baseline:.4f} (needs +{self.min_improvement:g})",
            metric=metric,
            baseline=baseline,
            metrics=candidate_run.metrics,
            baseline_metrics=baseline_metrics,
            sandbox_errors=candidate_run.errors,
            witness=witness,
        )

    def _baseline(self, document: Dict[str, Any], trials: int, context: Optional[Dict[str, Any]]) -> List[float]:
        sandbox = self.sandbox
        if sandbox is None:  # evaluate() returns before it ever asks for a baseline
            raise RuntimeError("no evaluator is configured: nothing can be measured")
        key = (sha256_text(canonical_json(document)), trials)
        if key not in self._baseline_cache:
            self._baseline_cache[key] = sandbox.evaluate(document, trials=trials, context=context).metrics
            if len(self._baseline_cache) > 64:
                del self._baseline_cache[next(iter(self._baseline_cache))]
        return list(self._baseline_cache[key])

    def _remember(self, candidate: Candidate, result: EvolutionResult) -> None:
        self.history.append(result.to_dict())
        overflow = len(self.history) - self.history_limit
        if overflow > 0:
            del self.history[:overflow]
