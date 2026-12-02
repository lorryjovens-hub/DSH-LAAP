"""CognitiveKernel: one persistent cognitive runtime.

The kernel ties the stateless operators together into a single loop in which
**nothing changes without an event**::

    perceive → goals → attend → plan → predict → govern → act → observe
            → recover → reflect → consolidate → checkpoint

Every box that changes the hot state goes through one ``TransitionEngine``
transition, so the log alone rebuilds the kernel and every ledger.

What a caller should know before using it
-----------------------------------------
* **One tick = at most one action.** :meth:`CognitiveKernel.step` runs one tick
  and returns an :class:`ActionResult`; :meth:`CognitiveKernel.run` repeats it
  until the kernel is idle, blocked, waiting for a confirmation or out of steps.
* **Governance decides, the kernel records.** An action that governance refuses
  is never executed; it becomes a ``GOVERNANCE_BLOCK`` event and, when a
  confirmation would unblock it, a pending entry that :meth:`confirm` approves.
* **Failures have a path.** retry → compensate → rollback → replan → escalate
  (``planning/recovery.py``); each decision is a ``RECOVERY`` event.
* **Reflection changes behaviour or says it did not.** The metacognitive strategy
  it writes is read by governance, planning and verification.
* **Time comes from a clock.** Pass a ``ManualClock`` for deterministic runs.

Identifiers and docstrings are English; the design document (``docs/``) is Chinese.
"""

from __future__ import annotations

import copy
import json
import logging
import threading
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from laap_kernel.agi.common import canonical_json, clamp, new_id, tokenize, utc_iso
from laap_kernel.agi.embodiment.protocol import (
    Action,
    Capability,
    CompositeEmbodiment,
    Embodiment,
    LocalEmbodiment,
    Observation,
)
from laap_kernel.agi.errors import (
    ConfigError,
    ContinuityError,
    GovernanceError,
    KernelError,
)
from laap_kernel.agi.evolution.safe_rsi import Candidate, SafeRSI, apply_mutation, level_of
from laap_kernel.agi.governance.permissions import (
    AUTHORIZATION_LEVELS,
    KernelPolicy,
    PolicyDecision,
    authorization_for,
    level_rank,
)
from laap_kernel.agi.governance.safety_kernel import SafetyKernel
from laap_kernel.agi.kernel.attention import AttentionSelector
from laap_kernel.agi.kernel.clock import Clock, SystemClock
from laap_kernel.agi.kernel.continuity import Continuity
from laap_kernel.agi.kernel.contracts import StateDelta, TransitionContext
from laap_kernel.agi.kernel.events import CognitiveEvent, EventRecord, EventType
from laap_kernel.agi.kernel.invariants import InvariantSet, TransitionInvariant
from laap_kernel.agi.kernel.lifecycle import LIFECYCLE_TRANSITIONS, RUNNING_STATES, LifecycleManager
from laap_kernel.agi.kernel.limits import TRUNCATED_KEY, KernelLimits, json_size, require_size, shorten
from laap_kernel.agi.kernel.locking import hold_state_dir, release_state_dir
from laap_kernel.agi.kernel.meta import (
    Metacognition,
    default_params,
    default_strategy,
    strategy_params,
)
from laap_kernel.agi.kernel.ops import apply_ops
from laap_kernel.agi.kernel.prediction import Prediction, WorldPredictor
from laap_kernel.agi.kernel.projections import LedgerOp, Projections
from laap_kernel.agi.kernel.state import CognitiveState, canonical_base
from laap_kernel.agi.kernel.store import CheckpointStore, EventStore
from laap_kernel.agi.kernel.transition import TransitionEngine, reject
from laap_kernel.agi.kernel.workspace import WorkingMemory
from laap_kernel.agi.memory.consolidation import MemoryConsolidator
from laap_kernel.agi.memory.life_history import EvidenceGrade, LifeHistoryStore, MemoryItem, MemoryKind
from laap_kernel.agi.model import ModelAdapter, NullModel, PromptPlanner
from laap_kernel.agi.motivation.goals import Goal, GoalDynamics
from laap_kernel.agi.motivation.psi import PSIMotivation
from laap_kernel.agi.planning.planner import KernelPlanner, Plan, PlanStep
from laap_kernel.agi.planning.recovery import Failure, RecoveryDecision, RecoveryPolicy
from laap_kernel.agi.subjectivity.agency import AgencyBoundary, AgencyRecord
from laap_kernel.agi.subjectivity.autobiography import AutobiographicalMemory, LifeEvent
from laap_kernel.agi.subjectivity.identity import IdentityLedger
from laap_kernel.agi.subjectivity.self_model import SelfModel
from laap_kernel.agi.version import KERNEL_VERSION
from laap_kernel.agi.world.adapter import WorldAdapter

__all__ = ["ActionResult", "CognitiveKernel"]

#: Library logger: the kernel never configures handlers, the host decides where
#: these lines go. Swallowing a failure and saying nothing would be worse.
_LOG = logging.getLogger("laap_kernel.agi.kernel")

#: Statuses that make :meth:`CognitiveKernel.run` stop: the kernel needs a
#: decision, a later moment, or there is simply nothing left to do.
STOP_STATUSES = frozenset({"no_action", "pending_confirmation", "blocked", "halted", "sleeping", "waiting"})

#: Governance rules after which the kernel waits and tries again, and for how long.
WAIT_SECONDS = {"rate_limit": 60.0, "budget": 2.0, "precondition": 2.0}

#: Governance rules that no later tick can fix on its own.
PERMANENT_RULES = frozenset({"authorization", "kernel_modification", "autonomy", "capability"})

#: How many times a waitable governance block may repeat before the goal is escalated.
MAX_WAIT_BLOCKS = 3

MEMORY_ADVICE = "Store the document outside the kernel and keep a reference in the memory."

#: Size of the bounded lists the kernel keeps in ``meta_state``.
RECENT_ACTIONS = 24
ESCALATIONS = 20
CHECKPOINT_LOG = 20
TERMINAL_GOALS = 50
PINNED_PERCEPTIONS = 2


def _bounded(value: Any, limit: int = 24) -> Any:
    """Shrink evidence so one event cannot carry an unbounded payload."""
    if isinstance(value, dict):
        if len(value) > limit:
            head = list(value.items())[:limit]
            return {str(k): _bounded(v, limit) for k, v in head} | {"_truncated": len(value) - limit}
        return {str(k): _bounded(v, limit) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        if len(value) > limit:
            return [_bounded(v, limit) for v in value[:limit]] + [f"... {len(value) - limit} more"]
        return [_bounded(v, limit) for v in value]
    if isinstance(value, str) and len(value) > 280:
        return value[:280] + "…"
    return value


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


@dataclass
class ActionResult:
    """What one tick (or one direct action) produced.

    ``status`` is one of ``executed`` | ``goal_completed`` | ``waiting`` |
    ``pending_confirmation`` | ``blocked`` | ``no_action`` | ``sleeping`` |
    ``halted``. ``success`` is the outcome of the action (``None`` when nothing
    ran). The first seven field names match ``Observation`` so that code written
    against the first version of the package keeps working.
    """

    status: str
    action_id: str = ""
    capability: str = ""
    goal_id: str = ""
    success: Optional[bool] = None
    data: Dict[str, Any] = field(default_factory=dict)
    error: str = ""
    timestamp: float = 0.0
    decision: Dict[str, Any] = field(default_factory=dict)
    recovery: Dict[str, Any] = field(default_factory=dict)
    seq: int = 0
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def __repr__(self) -> str:  # pragma: no cover - convenience only
        outcome = "" if self.success is None else f" success={self.success}"
        return f"ActionResult({self.status!r}{outcome}, detail={self.detail!r})"


class _EmbodimentRouter:
    """Stable embodiment reference.

    ``kernel.embodiment`` is this object for the whole life of the kernel. It
    forwards to whatever embodiment is currently attached, so a reference the
    host kept stays valid after :meth:`CognitiveKernel.bind_body` replaced the
    inside.
    """

    def __init__(self, inner: Embodiment) -> None:
        self._inner = inner
        self._kernel: Optional[CognitiveKernel] = None  # set by the kernel that owns this router

    @property
    def inner(self) -> Embodiment:
        return self._inner

    def _swap(self, inner: Embodiment) -> Embodiment:
        self._inner = inner
        return inner

    @property
    def name(self) -> str:
        """``local`` for the in-process body, ``a+b`` for several bound bodies."""
        bodies = getattr(self._inner, "bodies", None)
        if callable(bodies):
            return "+".join(sorted(str(name) for name in bodies())) or "none"
        return str(getattr(self._inner, "name", "") or type(self._inner).__name__.lower())

    def capabilities(self) -> List[Capability]:
        return list(self._inner.capabilities())

    def capability(self, name: str) -> Optional[Capability]:
        getter = getattr(self._inner, "capability", None)
        if callable(getter):
            return getter(name)
        for capability in self._inner.capabilities():
            if getattr(capability, "name", "") == name:
                return capability
        return None

    def execute(self, action: Action) -> Observation:
        return self._inner.execute(action)

    def owner(self, capability: str) -> Optional[str]:
        """Name of the body that provides ``capability``, as the attached embodiment routes it."""
        owner = getattr(self._inner, "owner", None)
        if callable(owner):
            return owner(capability)
        return str(getattr(self._inner, "name", "") or "") or None

    def health(self) -> Dict[str, Any]:
        return self._inner.health()

    def probe(self, action_id: str, body: str = "") -> Optional[str]:
        """Ask the body that ran an action (``body`` names it when several are bound) what became of it."""
        probe = getattr(self._inner, "probe", None)
        if not callable(probe):
            return None
        if body and isinstance(self._inner, CompositeEmbodiment):
            return self._inner.probe(action_id, body)
        return probe(action_id)

    def register(self, capability: Capability, handler: Callable[[Action], Observation]) -> Capability:
        """Declare an in-process capability.

        Kept from the first version of the package. It goes through the kernel,
        so the declaration is validated and recorded exactly as
        :meth:`CognitiveKernel.register_capability` does; a capability that
        existed only on the body would be one the kernel's state knows nothing about.
        """
        kernel = self._kernel
        if kernel is not None:
            return kernel.register_capability(capability, handler)
        register = getattr(self._inner, "register", None)
        if not callable(register):
            raise KernelError(
                "the attached embodiment does not take in-process handlers; "
                "use kernel.register_capability() or kernel.bind_body()"
            )
        return register(capability, handler)


class CognitiveKernel:
    """A persistent cognitive runtime: one agent, one log, one transition gate."""

    def __init__(
        self,
        agent_id: str,
        name: Optional[str] = None,
        state_dir: Optional[str] = None,
        *,
        world: Optional[WorldAdapter] = None,
        llm: Optional[ModelAdapter] = None,
        planner: Optional[KernelPlanner] = None,
        embodiment: Optional[Embodiment] = None,
        policy: Optional[KernelPolicy] = None,
        invariants: Optional[Sequence[TransitionInvariant]] = None,
        owner_grant: Optional[str] = None,
        backend: str = "sqlite",
        clock: Optional[Clock] = None,
        resume: bool = True,
        recovery: Optional[RecoveryPolicy] = None,
        metacognition: Optional[Metacognition] = None,
        psi: Optional[PSIMotivation] = None,
        goals: Optional[GoalDynamics] = None,
        rsi: Optional[SafeRSI] = None,
        fsync: bool = True,
        checkpoint_threshold: int = 4096,
        limits: Optional[KernelLimits] = None,
    ) -> None:
        """
        :param agent_id: stable id of this agent instance; part of the identity root.
        :param name: display name (defaults to ``agent_id``).
        :param state_dir: directory for the event log and checkpoints. ``None``
            keeps everything in memory (tests, sandboxes). With ``backend="memory"``
            a state directory is refused: nothing would be kept in it.
        :param world: optional external world model (legacy module, simulator).
        :param llm: optional language model; ``NullModel`` when absent.
        :param planner: optional planner; the default is the heuristic planner
            plus the model planner when ``llm`` can answer.
        :param embodiment: the body. Capabilities registered later through
            :meth:`register_capability` go to an in-process local body.
        :param policy: governance parameters; after the first run the policy
            stored in the log is authoritative (change it with ``change_policy``).
        :param owner_grant: secret that authorizes owner-level transitions. When
            it is not configured, owner-level transitions are impossible.
        :param backend: ``sqlite`` (default), ``jsonl`` or ``memory``.
        :param checkpoint_threshold: a boot replays from the latest checkpoint
            only once the log is longer than this. Below it a full replay is
            cheaper than trusting a file, and stricter.
        :param limits: how much of one perception, memory, goal, capability or
            action the kernel keeps inside its state and its log (see
            ``kernel/limits.py``). A deployment setting: it is not part of the log.
        :param resume: continue an existing log. ``False`` with an existing log is
            a configuration error: history is never truncated implicitly.
        """
        if not isinstance(agent_id, str) or not agent_id.strip():
            raise ConfigError("agent_id must be a non-empty string")
        if backend not in EventStore.BACKENDS:
            raise ConfigError(f"unknown event backend {backend!r}; expected one of {EventStore.BACKENDS}")
        if state_dir and backend == "memory":
            raise ConfigError(
                "backend='memory' keeps nothing on disk, so a state_dir would be misleading; "
                "pass state_dir=None or a durable backend"
            )
        self.agent_id = agent_id.strip()
        self.name = str(name) if name is not None else self.agent_id
        self._name_given = name is not None
        self.state_dir = str(state_dir) if state_dir else None
        self._lock = threading.RLock()
        self._closed = False
        self._ready = False  # True once genesis ran, or ready() finished a restart
        self._checkpoint_error = ""  # why the last checkpoint could not be written ("" when it could)
        self.limits = limits if limits is not None else KernelLimits()
        self.clock: Clock = clock or SystemClock()
        now = self.clock.now()

        # --- durable layer -----------------------------------------------------
        self._state_lock = hold_state_dir(self.state_dir) if self.state_dir else None
        try:
            self.store = EventStore(self.state_dir, backend, fsync=fsync)
        except BaseException:
            self._release_state_lock()
            raise
        try:
            self.checkpoints = CheckpointStore(self.state_dir)
            self.projections = Projections()
            self._register_ledgers()

            # --- stateless operators -------------------------------------------
            self.safety = SafetyKernel(policy)
            self.decision = self.safety.decision
            self.goals = goals or GoalDynamics()
            self.psi = psi or PSIMotivation()
            self.self_model = SelfModel()
            self.predictor = WorldPredictor()
            self.attention = AttentionSelector()
            self.workspace = WorkingMemory(capacity=self.safety.policy.workspace_capacity)
            self.identity = IdentityLedger(self.agent_id, self.name)
            self.meta = metacognition or Metacognition()
            self.recovery_policy = recovery or RecoveryPolicy(max_retries=self.safety.policy.max_retry_per_step)
            self.rsi = rsi or SafeRSI()
            self.world = world or WorldAdapter()
            self.llm = llm if llm is not None else NullModel()
            self.planner = planner or KernelPlanner(llm_planner=self._model_planner(self.llm), legacy=self.world.legacy)
            self.consolidator = MemoryConsolidator()
            self._local = LocalEmbodiment("local")
            self.embodiment = _EmbodimentRouter(embodiment if embodiment is not None else self._local)
            self.embodiment._kernel = self
            self.continuity = Continuity(
                self.store, self.checkpoints, self.projections, checkpoint_threshold=checkpoint_threshold
            )

            # --- state ----------------------------------------------------------
            existing = self.store.last_seq
            if existing and not resume:
                raise ConfigError(
                    f"state directory already holds {existing} event(s) for this kernel; "
                    "pass resume=True to continue it (history is never truncated implicitly)"
                )
            if existing:
                state, _, self.boot_info = self.continuity.replay()
            else:
                state = CognitiveState(agent_id=self.agent_id, name=self.name, created_at=now)
                self.boot_info = {"total": 0, "replayed": 0, "from_checkpoint": False}

            self.engine = TransitionEngine(state, InvariantSet(invariants), owner_grant=owner_grant)
            self.engine.guard = self._transition_guard
            self.engine.bind(self.store, self.projections)
            self.identity.bind(self.engine)
            self.lifecycle = LifecycleManager(self.engine, self.clock)

            if existing:
                self._resume(now)  # the rest of the boot waits for ready()
            else:
                self._genesis(now)
                self._ready = True
        except BaseException:
            self.store.close()
            self._release_state_lock()
            raise

    # ------------------------------------------------------------------ boot
    def _transition_guard(self, event: CognitiveEvent, live: CognitiveState, level: str) -> Optional[str]:
        """A terminated kernel is closed; only an owner's rollback may reopen it."""
        if live.lifecycle != "terminated":
            return None
        if event.type is EventType.RECOVERY and "seq" in event.payload and level == "owner":
            return None
        return "the kernel is terminated: no further transition is possible (rollback_to() can reopen it)"

    def _register_ledgers(self) -> None:
        """The four append-only ledgers; every item is rebuilt from the log's ``writes``."""
        self.memory = LifeHistoryStore()
        self.life = AutobiographicalMemory()
        self.agency = AgencyBoundary()
        memory_ledger = self.projections.register(
            "memory",
            key_field="memory_id",
            max_items=self.memory.max_items,
            factory=MemoryItem.from_dict,
            dumper=MemoryItem.to_dict,
        )
        life_ledger = self.projections.register(
            "life_events",
            key_field="event_id",
            max_items=self.life.max_events,
            factory=LifeEvent.from_dict,
            dumper=LifeEvent.to_dict,
        )
        agency_ledger = self.projections.register(
            "agency",
            key_field="action_id",
            max_items=self.agency.max_records,
            factory=AgencyRecord.from_dict,
            dumper=AgencyRecord.to_dict,
        )
        self.projections.register("lineage", key_field="event_id", max_items=50_000)
        self.memory.bind(memory_ledger)
        self.life.bind(life_ledger)
        self.agency.bind(agency_ledger)

    def _model_planner(self, model: Any) -> Optional[PromptPlanner]:
        return None if isinstance(model, NullModel) else PromptPlanner(model)

    def _default_meta(self, now: float) -> Dict[str, Any]:
        return {
            "kernel_version": KERNEL_VERSION,
            "strategy": default_strategy(now),
            "strategy_params": default_params(),
            "skills": {},
            "evolution": {"proposals": 0, "committed": 0, "rejected": 0, "held": 0, "last": None},
            "recent_actions": [],
            "reflects": 0,
            "last_reflect": None,
            "escalations": [],
            "actions_since_reflect": 0,
            "actions_since_checkpoint": 0,
            "steps": 0,
            "inflight": None,
            "calm_ticks": 0,
            "checkpoints": [],
            "last_consolidation": None,
        }

    def _genesis(self, now: float) -> EventRecord:
        """The first event: every initial fact, so the log alone rebuilds the kernel."""
        event = CognitiveEvent(
            EventType.GENESIS, {"agent_id": self.agent_id, "name": self.name}, actor="system", timestamp=now
        )

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            working.lifecycle = "booting"
            working.continuity_epoch = 1
            self.self_model.init(working)
            self.safety.seed(working)
            working.meta_state = self._default_meta(now)
            working.embodiment = self._embodiment_snapshot(now)
            working.world_state = {"conditions": self.world.conditions(), "facts": {}, "model": {}, "updated_at": now}
            self.predictor.init(working)  # the full schema now, so live reads never create keys
            working.attention_target = "idle"
            _, op = self.life.stage(
                title="created",
                description=f"kernel {working.name!r} created",
                kind="lifecycle",
                now=now,
                event_id=new_id("life", 12),
                importance=0.9,
                identity_link=0.0,
                evidence={"agent_id": working.agent_id, "kernel_version": KERNEL_VERSION},
            )
            event.payload["capabilities"] = sorted(working.embodiment["capabilities"])
            return StateDelta(
                summary=f"genesis of {working.name!r}",
                evidence={"agent_id": working.agent_id, "capabilities": len(working.embodiment["capabilities"])},
                writes=[op],
            )

        record = self.engine.apply(event, mutate, actor="system", base=canonical_base())
        self.lifecycle.wake("boot")
        return record

    def _resume(self, now: float) -> None:
        """Continue an existing log: take its policy and schema from it.

        What this cannot do is settle an interrupted action or say what the body
        can do: the host has not bound its bodies yet. That part of the boot
        waits for :meth:`ready`.
        """
        self.identity.assert_consistent(self.agent_id, self.name if self._name_given else None)
        if not self._name_given:
            # The host did not pin a name: this kernel is called what its log says.
            self.name = str(self.identity.facts().get("name") or self.name)
        self._adopt_state()
        self._migrate(now)

    def _release_state_lock(self) -> None:
        handle, self._state_lock = getattr(self, "_state_lock", None), None
        release_state_dir(handle)

    def _adopt_state(self) -> None:
        """Take the settings the host did not pin from the state that was just loaded or rolled back."""
        self.safety.adopt(self.state)
        self.recovery_policy.max_retries = self.safety.policy.max_retry_per_step
        self.workspace.capacity = self.safety.policy.workspace_capacity

    def ready(self, *, now: Optional[float] = None) -> Dict[str, Any]:
        """Finish booting once the host has bound its bodies. Idempotent.

        After a restart the kernel is built from the log alone. It cannot know
        what became of an action the previous process started, nor what its
        bodies can do now, until the host has bound them again. So the last
        part of the boot happens here: settle an interrupted action, record
        what the body can do, and wake up. Every method that acts or thinks
        calls this first, so a host that never calls it still gets a kernel
        that is ready -- just with whatever bodies were bound by then.
        """
        self._require_open()
        now = self._now(now)
        with self._lock:
            if self._ready:
                return {"ready": True, "changed": False}
            changed = False
            if self.state.meta_state.get("inflight"):
                self._reconcile_inflight(now)
                changed = True
            if self.state.lifecycle != "terminated":  # a terminated kernel is closed: nothing is recorded
                changed = self._resync_embodiment(now, reason="resume") is not None or changed
                if self.state.lifecycle == "recovering":
                    self.lifecycle.wake("recovery completed", now=now)
                elif self.state.lifecycle == "booting":
                    self.lifecycle.wake("boot completed after a restart", now=now)
            self._ready = True
            return {"ready": True, "changed": changed}

    def _ensure_ready(self) -> None:
        self._require_open()
        if not self._ready:
            self.ready()

    def _require_open(self) -> None:
        if self._closed:
            raise KernelError("this kernel is closed: open it again on the same state directory to continue")

    def _migrate(self, now: float) -> Optional[EventRecord]:
        """Fill in meta-state keys an older log does not have (explicit, replayable)."""
        meta = self.state.meta_state
        patch = {key: value for key, value in self._default_meta(now).items() if key not in meta}
        if not patch:
            return None
        event = CognitiveEvent(EventType.MIGRATE, {"added": sorted(patch)}, actor="system", timestamp=now)

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            for key, value in patch.items():
                working.meta_state.setdefault(key, copy.deepcopy(value))
            return StateDelta(summary=f"schema: added {sorted(patch)}", evidence={"added": sorted(patch)})

        return self.engine.apply(event, mutate, actor="system")

    def _reconcile_inflight(self, now: float) -> str:
        """Settle an action the previous process committed to but never recorded."""
        inflight = dict(self.state.meta_state.get("inflight") or {})
        action_id = str(inflight.get("action_id", ""))
        verdict = "unknown"
        probed = self.embodiment.probe(action_id, str(inflight.get("body", "") or ""))
        if isinstance(probed, str) and probed.lower() in ("executed", "failed", "not_run"):
            verdict = probed.lower()
        action = Action(
            capability=str(inflight.get("capability", "")),
            arguments=dict(inflight.get("arguments") or {}),
            risk=float(inflight.get("risk", 0.0) or 0.0),
            reversible=bool(inflight.get("reversible", True)),
            authorization=str(inflight.get("authorization", "system")),
            goal_id=str(inflight.get("goal_id", "")),
            action_id=action_id,
            source=str(inflight.get("source", "system")),
            step_id=str(inflight.get("step_id", "")),
        )
        cost = float(inflight.get("cost", 0.0) or 0.0)
        if verdict == "not_run":
            event = CognitiveEvent(EventType.RECOVERY, {"action_id": action_id, "verdict": verdict}, timestamp=now)

            def refund(working: CognitiveState, context: TransitionContext) -> StateDelta:
                self.safety.recover(working, amount=cost)  # the charge is given back: nothing happened
                working.meta_state["inflight"] = None
                goal = working.goals.get(action.goal_id) if action.goal_id else None
                step = self._step_in(goal, action.step_id)
                if step is not None:
                    step["status"] = "pending"
                    step["note"] = "retried after a restart: the action never reached the body"
                return StateDelta(summary="inflight action never ran", evidence={"verdict": verdict, "refund": cost})

            self.engine.apply(event, refund, actor="kernel")
            return verdict

        observation = Observation(
            success=(verdict == "executed"),
            data={"reconciled": True, "verdict": verdict},
            error="" if verdict == "executed" else "the outcome could not be determined after a restart",
            timestamp=float(inflight.get("started_at", now) or now),
            action_id=action_id,
            transient=False,
            body=str(inflight.get("body", "")),
        )
        predicted = None
        if isinstance(inflight.get("predicted"), dict):
            predicted = Prediction(
                target=str(inflight["predicted"].get("target", action.capability)),
                expected=dict(inflight["predicted"].get("expected") or {}),
                confidence=float(inflight["predicted"].get("confidence", 0.0) or 0.0),
                basis=str(inflight["predicted"].get("basis", "history")),
                made_at=float(inflight["predicted"].get("made_at", now) or now),
            )
        goal = self.state.goal(action.goal_id) if action.goal_id else None
        step = self._step_in(goal, action.step_id)
        record = self._record_outcome(
            action,
            observation,
            predicted,
            cost=cost,
            now=now,
            initiator=str(inflight.get("initiator", "kernel")),
            parent="",
        )
        if not observation.success and goal is not None and step is not None:
            capability = self.capability(action.capability)
            self._recover(action, observation, capability, goal, step, now=now, parent=record.event.event_id)
        return verdict

    # ------------------------------------------------------------- capabilities
    @staticmethod
    def _as_capability(capability: Any) -> Capability:
        """Accept a ``Capability``, a plain dict or any object with the same attributes."""
        if isinstance(capability, Capability):
            return capability
        known = Capability.__dataclass_fields__
        if isinstance(capability, dict):
            return Capability(**{k: v for k, v in capability.items() if k in known})
        if capability is not None and all(hasattr(capability, key) for key in known):
            return Capability(**{key: getattr(capability, key) for key in known})
        raise ConfigError(f"cannot interpret {capability!r} as a capability")

    @staticmethod
    def _jsonable(value: Any, what: str) -> Any:
        """Return ``value`` as JSON-native data; anything else is a configuration error."""
        try:
            return json.loads(canonical_json(value))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{what} must be JSON-native data: {exc}") from exc

    def _check_capability(self, capability: Capability) -> None:
        name = str(capability.name or "").strip()
        if not name:
            raise ConfigError("a capability needs a name")
        try:
            risk = float(capability.risk)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"capability {name!r}: risk must be a number") from exc
        if not 0.0 <= risk <= 1.0:
            raise ConfigError(f"capability {name!r}: risk must be in [0, 1], got {risk}")
        for key in ("cost", "latency_s"):
            try:
                if float(getattr(capability, key)) < 0.0:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"capability {name!r}: {key} must be a non-negative number") from exc
        if capability.authorization not in AUTHORIZATION_LEVELS[1:]:
            raise ConfigError(f"capability {name!r}: authorization must be one of {AUTHORIZATION_LEVELS[1:]}")
        if int(capability.rate_limit_per_minute or 0) < 0:
            raise ConfigError(f"capability {name!r}: rate_limit_per_minute must be >= 0")
        entry = self._jsonable(capability.to_dict(), f"capability {name!r}")
        require_size(entry, self.limits.capability_bytes, f"capability {name!r}", "Describe the capability briefly.")

    def capabilities(self) -> List[Capability]:
        self._require_open()
        return [self._as_capability(capability) for capability in self.embodiment.capabilities()]

    def capability(self, name: str) -> Optional[Capability]:
        self._require_open()
        found = self.embodiment.capability(name)
        return self._as_capability(found) if found is not None else None

    def _check_action_size(self, action: Action) -> None:
        """The arguments of an action sit in the state between intent and outcome, and in the log."""
        require_size(
            action.arguments,
            self.limits.action_bytes,
            f"arguments of action {action.capability!r}",
            "Write the data to a file or a store the body can read, and pass a reference.",
        )

    def _body_of(self, capability: Optional[Capability]) -> str:
        """The body that provides a capability, as the router routes it.

        A ``Capability`` object carries a ``body`` field, but a descriptor can
        be written once and bound to several bodies; which body actually runs
        the capability is a fact of the router, so that is what is recorded.
        """
        if capability is None:
            return ""
        return str(self.embodiment.owner(capability.name) or capability.body or "")

    def _capability_table(self) -> Dict[str, Dict[str, Any]]:
        table: Dict[str, Dict[str, Any]] = {}
        for capability in self.capabilities():
            self._check_capability(capability)
            entry = self._jsonable(capability.to_dict(), f"capability {capability.name!r}")
            entry["body"] = self._body_of(capability)
            table[capability.name] = entry
        return table

    def _body_names(self) -> List[str]:
        inner = self.embodiment.inner
        bodies = getattr(inner, "bodies", None)
        if callable(bodies):
            return sorted(str(name) for name in bodies())
        return [str(getattr(inner, "name", "local"))]

    def _model_description(self) -> Dict[str, Any]:
        return self._jsonable(self.llm.describe(), "model description")

    def _embodiment_snapshot(self, now: float) -> Dict[str, Any]:
        return {
            "bodies": self._body_names(),
            "capabilities": self._capability_table(),
            "model": self._model_description(),
            "updated_at": float(now),
        }

    def _resync_embodiment(
        self, now: float, *, reason: str, legacy_modules: Optional[List[str]] = None
    ) -> Optional[EventRecord]:
        """Record a change in what the body can do (the snapshot lives in the state)."""
        self._require_open()
        current = self.state.embodiment.get("capabilities") or {}
        table = self._capability_table()
        model = self._model_description()
        modules = self.state.embodiment.get("legacy_modules") or []
        wanted_modules = sorted(modules if legacy_modules is None else legacy_modules)
        if current == table and (self.state.embodiment.get("model") or {}) == model and modules == wanted_modules:
            return None
        added = sorted(set(table) - set(current))
        removed = sorted(set(current) - set(table))
        changed = sorted(name for name in set(table) & set(current) if table[name] != current[name])
        bodies = self._body_names()
        event = CognitiveEvent(
            EventType.EMBODIMENT_CHANGE,
            {"added": added, "removed": removed, "changed": changed, "reason": reason[:200]},
            timestamp=now,
        )

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            working.embodiment = {
                "bodies": bodies,
                "capabilities": table,
                "model": model,
                "updated_at": float(now),
                "legacy_modules": wanted_modules,
            }
            working.meta_state["legacy_modules"] = wanted_modules  # name kept from the first version
            writes: List[LedgerOp] = []
            if added or removed:
                _, op = self.life.stage(
                    title="body changed",
                    description=f"capabilities added {added}, removed {removed} ({reason})",
                    kind="embodiment",
                    now=now,
                    event_id=new_id("life", 12),
                    importance=0.6,
                    identity_link=0.0,
                    evidence={"added": added, "removed": removed, "reason": reason[:200]},
                )
                writes.append(op)
            return StateDelta(
                summary=f"embodiment changed: +{len(added)} -{len(removed)} ~{len(changed)} ({reason})",
                evidence={"added": added, "removed": removed, "changed": changed, "reason": reason[:200]},
                writes=writes,
            )

        return self.engine.apply(event, mutate, actor="kernel")

    def register_capability(
        self,
        capability: Any,
        handler: Optional[Callable[[Action], Observation]] = None,
        *,
        now: Optional[float] = None,
    ) -> Capability:
        """Declare a capability the kernel may use; ``handler`` makes it executable in-process.

        The declaration is validated first, registered on the body second and
        recorded in a transition third; if the transition fails the registration
        is undone, so the state and the body never disagree.
        """
        now = self._now(now)
        capability = self._as_capability(capability)
        self._check_capability(capability)
        with self._lock:
            inner = self.embodiment.inner
            target: Optional[LocalEmbodiment] = None
            previous: Optional[Callable[[Action], Observation]] = None
            existed: Optional[Capability] = None
            if handler is not None:
                if isinstance(inner, LocalEmbodiment):
                    target = inner
                else:
                    composite = (
                        inner
                        if isinstance(inner, CompositeEmbodiment)
                        else self.bind_body(self._local, now=now, resync=False)
                    )
                    if self._local.name not in composite.bodies():
                        composite.bind(self._local)
                    target = self._local
                existed = target.capability(capability.name)
                previous = target.handlers.get(capability.name)
                target.register(capability, handler)
                bound = self.embodiment.inner
                if isinstance(bound, CompositeEmbodiment):
                    bound.refresh(target.name)
            elif self.capability(capability.name) is None:
                raise ConfigError(f"capability {capability.name!r} is not provided by any bound body; pass a handler")
            try:
                self._resync_embodiment(now, reason="register_capability")
            except BaseException:
                if target is not None:
                    if existed is not None and previous is not None:
                        target.register(existed, previous)
                    else:
                        target.unregister(capability.name)
                    bound = self.embodiment.inner
                    if isinstance(bound, CompositeEmbodiment):
                        bound.refresh(target.name)
                raise
            return capability

    def bind_body(self, body: Embodiment, *, now: Optional[float] = None, resync: bool = True) -> CompositeEmbodiment:
        """Attach a body (device, service, coding agent). Capability names must be unique."""
        now = self._now(now)
        with self._lock:
            inner = self.embodiment.inner
            if isinstance(inner, CompositeEmbodiment):
                composite = inner
            else:
                composite = CompositeEmbodiment()
                composite.bind(inner)
                self.embodiment._swap(composite)
            composite.bind(body)  # raises ValueError on a duplicate capability name
            body_name = str(getattr(body, "name", type(body).__name__))
            if resync:
                self._resync_embodiment(now, reason=f"bind body {body_name}")
            return composite

    def unbind_body(self, name: str, *, now: Optional[float] = None) -> bool:
        """Detach a bound body; its capabilities leave the kernel through a transition.

        Returns ``False`` when no body of that name is bound. If recording the
        change fails, the body is bound again, so the state and the router never
        disagree.
        """
        now = self._now(now)
        with self._lock:
            composite = self.embodiment.inner
            if not isinstance(composite, CompositeEmbodiment):
                return False
            body = composite.body(name)
            if body is None or not composite.unbind(name):
                return False
            try:
                self._resync_embodiment(now, reason=f"unbind body {name}")
            except BaseException:
                composite.bind(body)
                raise
            return True

    def attach_legacy(self, names: Iterable[str], *, now: Optional[float] = None) -> Optional[EventRecord]:
        """Record which legacy (pre-kernel) modules advise this kernel.

        A legacy module is an advisor behind a body or a world adapter; it never
        writes the state. Only its *name* is recorded, through a transition, so
        the log says what the kernel was connected to at any point in time.
        """
        now = self._now(now)
        wanted = sorted({str(name).strip() for name in names if str(name).strip()})
        with self._lock:
            return self._resync_embodiment(now, reason="legacy modules attached", legacy_modules=wanted)

    def attach_world(self, world: Any = None, *, now: Optional[float] = None) -> Optional[EventRecord]:
        """Attach an external world model (or replace the one in place).

        The world is not a second source of truth: it may report conditions and
        estimates, never writes. What it reports at attach time is recorded in
        ``state.world_state`` through a transition, so a replay sees the same
        conditions the kernel saw.
        """
        now = self._now(now)
        adapter = world if isinstance(world, WorldAdapter) else WorldAdapter(world)
        with self._lock:
            self._require_open()
            previous = self.world
            self.world = adapter
            self.planner.legacy = adapter.legacy
            conditions = adapter.conditions()
            if adapter.legacy is None and conditions == (self.state.world_state.get("conditions") or {}):
                return None
            event = CognitiveEvent(
                EventType.WORLD_CHANGE,
                {
                    "world": type(adapter.legacy).__name__ if adapter.legacy is not None else None,
                    "previous": type(previous.legacy).__name__ if previous.legacy is not None else None,
                    "conditions": conditions,
                },
                timestamp=now,
            )

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                working.world_state["conditions"] = conditions
                working.world_state["updated_at"] = float(now)
                return StateDelta(summary="external world attached", evidence={"conditions": conditions})

            return self.engine.apply(event, mutate, actor="kernel")

    # ---------------------------------------------------------------- helpers
    @property
    def state(self) -> CognitiveState:
        return self.engine.state

    def _now(self, now: Optional[float]) -> float:
        return float(now) if now is not None else float(self.clock.now())

    def _probe(self) -> CognitiveState:
        """Private copy for read-only inspections whose helpers fill in defaults."""
        return copy.deepcopy(self.state)

    @staticmethod
    def _step_in(goal: Optional[Dict[str, Any]], step_id: str) -> Optional[Dict[str, Any]]:
        if not goal or not step_id:
            return None
        for step in goal.get("plan") or []:
            if step.get("step_id") == step_id:
                return step
        return None

    def _step_holding(self, state: CognitiveState, action_id: str) -> Optional[Dict[str, Any]]:
        for goal in state.goals.values():
            for step in goal.get("plan") or []:
                if step.get("pending_action_id") == action_id:
                    return step
        return None

    @staticmethod
    def _memory_ref(item: MemoryItem) -> Dict[str, Any]:
        return {
            "memory_id": item.memory_id,
            "kind": item.kind.value,
            "salience": item.salience,
            "trust": item.trust,
            "text": item.text[:160],
            "tokens": item.tokens[:12],
        }

    def _identity_link(self, initiator: str) -> float:
        """How much of an event is the agent's own doing (0 = done to it, 1 = its own)."""
        return {"kernel": 1.0, "recovery": 0.5, "planner": 0.5}.get(initiator, 0.0)

    def _effective_authorization(
        self,
        action: Action,
        capability: Optional[Capability],
        goal_source: str,
        explicit: Optional[str],
        grant: str,
    ) -> str:
        """The level this action holds: an explicit claim, else the lower of declaration and origin."""
        if explicit:
            if explicit == "owner" and not self.engine.check_owner(grant):
                raise GovernanceError(["owner authorization failed: missing or invalid grant"])
            if explicit not in AUTHORIZATION_LEVELS:
                raise GovernanceError([f"unknown authorization level {explicit!r}"])
            return explicit
        declared = str(getattr(action, "authorization", "") or "system")
        if capability is not None and level_rank(capability.authorization) > level_rank(declared):
            declared = str(capability.authorization)
        origin_source = goal_source if getattr(action, "goal_id", "") else (getattr(action, "source", "") or "system")
        origin = authorization_for(origin_source, self.safety.policy)
        return declared if level_rank(declared) < level_rank(origin) else origin

    def _planning_context(self, goal: Dict[str, Any]) -> Dict[str, Any]:
        """What the planner may look at besides the goal itself (bounded)."""
        text = str(goal.get("description", ""))
        weights = strategy_params(self.state)["recall"]
        memories = self.memory.recall(text, limit=3, now=self.clock.now(), weights=weights)
        return {
            "memories": [item.text[:200] for item in memories],
            "workspace": [
                str(item.get("content", {}).get("text", ""))[:200]
                for item in self.state.workspace
                if item.get("content", {}).get("text")
            ][:5],
            "constraints": {
                "excluded_capabilities": list(goal.get("excluded_capabilities") or []),
                "replans": int(goal.get("replans", 0)),
                "last_error": str(goal.get("last_error") or "")[:200],
            },
        }

    # ------------------------------------------------------------------ perceive
    def ingest(
        self,
        payload: Any,
        source: str = "external",
        *,
        kind: str = "perception",
        importance: Optional[float] = None,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Perceive something (a message, a fact, an event) and let attention place it.

        A ``dict`` payload may carry ``conditions`` (booleans the world reports)
        and scalar values, which update ``world_state``; everything else is kept
        as the content of the perceived item. ``source="external"`` marks a human
        or another system as the origin and is pinned in working memory.
        """
        self._ensure_ready()
        now = self._now(now)
        if isinstance(payload, str):
            content: Dict[str, Any] = {"text": payload}
        elif isinstance(payload, dict):
            content = dict(payload)
        else:
            content = {"value": payload}
        content = self._jsonable(content, "perception payload")
        conditions = content.pop("conditions", None)
        if conditions is not None and not isinstance(conditions, dict):
            raise ConfigError("perception 'conditions' must be a mapping of booleans")
        # Working memory is context, not storage: a perception that does not fit is shortened, not kept whole.
        content, original_bytes = shorten(content, self.limits.perception_bytes)
        external = source in ("external", "user")
        if importance is None:
            importance = 0.7 if external else 0.45
        text = str(content.get("text") or content.get("summary") or content.get("title") or "")
        intensity = float(content.get("intensity", 0.7 if external else 0.45))
        item_id = new_id("perc", 12)
        event = CognitiveEvent(EventType.PERCEIVE, {}, actor="user" if external else "kernel", timestamp=now)

        with self._lock:
            weights = strategy_params(self.state)["attention"]

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                world = working.world_state
                facts = world.setdefault("facts", {})
                for key, value in content.items():
                    if _scalar(value) and key not in ("text", "summary", "title", "intensity", TRUNCATED_KEY):
                        facts[key] = value
                for key in list(facts)[: max(len(facts) - 64, 0)]:
                    facts.pop(key)
                if conditions:
                    world["conditions"] = {
                        **(world.get("conditions") or {}),
                        **{k: bool(v) for k, v in conditions.items()},
                    }
                ring = world.setdefault("perceptions", [])
                ring.append({"id": item_id, "source": source, "kind": kind, "at": float(now), "text": text[:200]})
                ring[:] = ring[-32:]

                item_content = {**content, "intensity": intensity}
                candidate = {"kind": kind, "content": item_content}
                score = round(self.attention.score(candidate, working, weights=weights), 6)
                if external:
                    self._unpin_oldest_perceptions(working, keep=PINNED_PERCEPTIONS - 1)
                placed = self.workspace.add(
                    working,
                    kind,
                    item_content,
                    salience=max(score, 0.05),
                    now=now,
                    pinned=external,
                    item_id=item_id,
                )
                if placed is not None:
                    working.attention_target = placed["item_id"]
                working.vector.attention = max(float(working.vector.attention), score)
                writes: List[LedgerOp] = []
                if external or float(importance) >= 0.7:
                    _, op = self.life.stage(
                        title=f"{source}: {text[:60]}" if text else f"{source} sent a {kind}",
                        description=text[:300] or str({k: v for k, v in list(content.items())[:3]})[:300],
                        kind="perception",
                        now=now,
                        event_id=new_id("life", 12),
                        importance=importance,
                        identity_link=0.0,
                    )
                    writes.append(op)
                event.payload.update({"source": source, "kind": kind, "score": score, "attended": placed is not None})
                return StateDelta(
                    summary=f"perceived {kind} from {source}",
                    evidence={"source": source, "score": score, "attended": placed is not None, "item_id": item_id},
                    writes=writes,
                )

            record = self.engine.apply(event, mutate, actor="user" if external else "kernel")
            return {
                "item_id": item_id,
                "score": record.evidence.get("score"),
                "attended": bool(record.evidence.get("attended")),
                "seq": record.seq,
                "bytes": json_size(content),
                "truncated": original_bytes > self.limits.perception_bytes,
            }

    @staticmethod
    def _unpin_oldest_perceptions(state: CognitiveState, keep: int) -> None:
        pinned = [item for item in state.workspace if item.get("pinned") and item.get("kind") == "perception"]
        for item in pinned[: max(len(pinned) - keep, 0)]:
            item["pinned"] = False

    def select_attention(self, query: str = "", *, now: Optional[float] = None, limit: int = 5) -> Dict[str, Any]:
        """Choose the focus of attention, refresh the recalled context, record it (``ATTEND``)."""
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            goal = self.state.goal() or {}
            text = str(query or goal.get("description", ""))
            recalled = self.memory.recall(text, limit=limit, now=now, weights=strategy_params(self.state)["recall"])
            tokens = set(tokenize(text))
            event = CognitiveEvent(EventType.ATTEND, {}, actor="kernel", timestamp=now)

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                working.memory_context = [self._memory_ref(item) for item in recalled][
                    : self.safety.policy.working_memory_capacity
                ]
                focus: Optional[Dict[str, Any]] = None
                if tokens:
                    ranked = sorted(
                        enumerate(working.workspace),
                        key=lambda pair: (
                            -(
                                float(pair[1].get("salience", 0.0))
                                + 0.25 * len(tokens & set(pair[1].get("content", {}).get("tokens", [])))
                            ),
                            pair[0],
                        ),
                    )
                    focus = ranked[0][1] if ranked else None
                if focus is None:
                    focus = self.workspace.focus(working)
                if focus is not None:
                    working.attention_target = str(focus.get("item_id", "idle"))
                    self.workspace.touch(working, working.attention_target, now)
                    working.vector.attention = clamp(0.4 + 0.6 * float(focus.get("salience", 0.5)))
                else:
                    working.attention_target = "idle"
                    working.vector.attention = float(working.vector.attention) * 0.5
                event.payload.update(
                    {
                        "query": text[:120],
                        "focus": working.attention_target,
                        "recalled": [m.memory_id for m in recalled],
                    }
                )
                return StateDelta(
                    summary=f"attention on {working.attention_target}",
                    evidence={"focus": working.attention_target, "recalled": len(recalled)},
                )

            record = self.engine.apply(event, mutate, actor="kernel")
            return {
                "focus": self.state.attention_target,
                "recalled": [item.to_dict() for item in recalled],
                "seq": record.seq,
            }

    def _focus_goal(self, goal_id: str, now: float) -> Optional[EventRecord]:
        """Put the active goal back in the focus of attention and recall what is known about it."""
        goal = self.state.goals.get(goal_id)
        if goal is None:
            return None
        item_id = f"goal_{goal_id}"
        if self.workspace.get(self.state, item_id) is not None and self.state.attention_target == item_id:
            return None
        recalled = self.memory.recall(
            str(goal.get("description", "")), limit=5, now=now, weights=strategy_params(self.state)["recall"]
        )
        event = CognitiveEvent(EventType.ATTEND, {"goal_id": goal_id}, actor="kernel", timestamp=now)

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            current = working.goals.get(goal_id)
            if current is None:
                reject(f"goal {goal_id} vanished before it could be attended")
            assert current is not None
            content = {
                "text": str(current.get("description", ""))[:300],
                "goal_id": goal_id,
                "progress": float(current.get("progress", 0.0)),
                "plan_steps": len(current.get("plan") or []),
                "plan_cursor": int(current.get("plan_cursor", 0)),
                "layer": int(current.get("layer", 1)),
                "source": str(current.get("source", "external")),
                "tokens": tokenize(str(current.get("description", ""))),
            }
            existing = self.workspace.get(working, item_id)
            if existing is not None:
                existing["content"] = content
                existing["pinned"] = True
                existing["salience"] = max(float(existing.get("salience", 0.0)), 0.9)
            else:
                self._place(working, "goal", content, salience=0.9, now=now, goal_id=goal_id, item_id=item_id)
            working.memory_context = [self._memory_ref(item) for item in recalled][
                : self.safety.policy.working_memory_capacity
            ]
            working.attention_target = item_id
            working.vector.attention = max(float(working.vector.attention), 0.8)
            return StateDelta(
                summary=f"attention on goal {goal_id}", evidence={"goal_id": goal_id, "recalled": len(recalled)}
            )

        return self.engine.apply(event, mutate, actor="kernel")

    def _place(
        self,
        state: CognitiveState,
        kind: str,
        content: Dict[str, Any],
        *,
        salience: float,
        now: float,
        item_id: str,
        goal_id: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Pin an item that must stay in working memory (the active goal).

        When the buffer is full, room is made among the unpinned items first and
        among older pinned perceptions second. Only a buffer made of pinned
        goals alone can still refuse.
        """
        placed = self.workspace.add(
            state, kind, content, salience=salience, now=now, goal_id=goal_id, pinned=True, item_id=item_id
        )
        if placed is not None:
            return placed
        spare = [index for index, item in enumerate(state.workspace) if not item.get("pinned")]
        if not spare:
            self._unpin_oldest_perceptions(state, keep=0)
            spare = [index for index, item in enumerate(state.workspace) if not item.get("pinned")]
        if not spare:
            return None
        state.workspace.pop(min(spare, key=lambda index: float(state.workspace[index].get("salience", 0.0))))
        return self.workspace.add(
            state, kind, content, salience=salience, now=now, goal_id=goal_id, pinned=True, item_id=item_id
        )

    # -------------------------------------------------------------------- goals
    def propose_goal(
        self,
        description: str,
        source: str = "external",
        priority: float = 0.5,
        *,
        layer: Optional[int] = None,
        success_criteria: Optional[List[str]] = None,
        parent_id: str = "",
        owner: str = "",
        now: Optional[float] = None,
    ) -> Goal:
        """Add a goal (``GOAL_CREATE``). An open goal with the same description is returned as is."""
        self._ensure_ready()
        now = self._now(now)
        require_size(
            str(description),
            self.limits.goal_bytes,
            "goal description",
            "Put the details in a document and describe the goal briefly.",
        )
        goal = self.goals.build(
            description,
            source,
            priority,
            layer=layer,
            owner=owner,
            success_criteria=success_criteria,
            parent_id=parent_id,
            now=now,
        )
        with self._lock:
            policy = self.safety.policy
            if goal.source == "internal" and policy.autonomy_level == "none":
                raise GovernanceError(["internal goals are disabled while autonomy_level is 'none'"])
            wanted = " ".join(tokenize(goal.description))
            for existing in self.state.goals.values():
                if (
                    existing.get("status") in ("pending", "active")
                    and " ".join(tokenize(str(existing.get("description", "")))) == wanted
                ):
                    return Goal.from_record(existing)
            actor = "kernel" if goal.source in ("internal", "system", "maintenance") else "user"
            event = CognitiveEvent(
                EventType.GOAL_CREATE,
                {
                    "goal_id": goal.goal_id,
                    "description": goal.description[:200],
                    "source": goal.source,
                    "priority": goal.priority,
                    "layer": goal.layer,
                },
                actor=actor,
                timestamp=now,
            )

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                self.goals.add(working, goal)
                _, op = self.life.stage(
                    title=f"goal: {goal.description[:60]}",
                    description=goal.description[:300],
                    kind="goal",
                    now=now,
                    event_id=new_id("life", 12),
                    goal_id=goal.goal_id,
                    importance=max(0.3, float(goal.priority)),
                    identity_link=1.0 if goal.source == "internal" else 0.0,
                )
                return StateDelta(
                    summary=f"goal proposed: {goal.description[:80]}",
                    evidence={"goal_id": goal.goal_id, "source": goal.source},
                    writes=[op],
                )

            self.engine.apply(event, mutate, actor=actor)
            return goal

    def open_goals(self) -> List[Dict[str, Any]]:
        return copy.deepcopy(self.goals.open_goals(self.state))

    def set_goal_status(
        self, goal_id: str, status: str, *, reason: str = "", now: Optional[float] = None
    ) -> Dict[str, Any]:
        """Pause, resume, drop or reopen a goal on the caller's behalf (``GOAL_UPDATE``)."""
        self._ensure_ready()
        now = self._now(now)
        if status not in ("paused", "pending", "dropped"):
            raise ConfigError("status must be one of: paused, pending, dropped")
        with self._lock:
            if goal_id not in self.state.goals:
                raise KernelError(f"unknown goal {goal_id!r}")
            event = CognitiveEvent(
                EventType.GOAL_UPDATE,
                {"goal_id": goal_id, "status": status, "reason": reason[:200]},
                actor="user",
                timestamp=now,
            )

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                if status == "paused":
                    self.goals.pause(working, goal_id, now)
                elif status == "dropped":
                    self.goals.drop(working, goal_id, now, reason=reason)
                else:
                    self.goals.resume(working, goal_id, now)
                    current = working.goals[goal_id]
                    current["last_error"] = reason[:200]
                    for step in current.get("plan") or []:
                        if step.get("status") in ("blocked", "denied"):
                            step["status"] = "pending"
                            step.pop("retry_at", None)
                self.workspace.drop(working, f"goal_{goal_id}")
                return StateDelta(
                    summary=f"goal {goal_id} -> {status}", evidence={"goal_id": goal_id, "status": status}
                )

            record = self.engine.apply(event, mutate, actor="user")
            return {"goal_id": goal_id, "status": status, "seq": record.seq}

    # -------------------------------------------------------------------- govern
    def authorize(
        self,
        action: Action,
        *,
        authorization: Optional[str] = None,
        grant: str = "",
        now: Optional[float] = None,
        goal: Optional[Dict[str, Any]] = None,
        predicted: Optional[Prediction] = None,
    ) -> PolicyDecision:
        """Read-only governance decision for ``action`` right now."""
        self._require_open()
        now = self._now(now)
        with self._lock:
            capability = self.capability(action.capability)
            if goal is None:
                goal = self.state.goal(action.goal_id) if action.goal_id else None
            goal_source = str(goal.get("source", "external")) if goal else (getattr(action, "source", "") or "system")
            goal_layer = int(goal.get("layer", 1)) if goal else None
            level = self._effective_authorization(action, capability, goal_source, authorization, grant)
            if predicted is None:
                predicted = self._predict(action, now)
            # A capability the kernel has merely never tried must not force a
            # confirmation; one its own experience expects to fail should.
            expected_success = self.predictor.trust(self.state, action.capability)
            return self.safety.evaluate(
                self.state,
                action,
                capability,
                authorization=level,
                now=now,
                goal_source=goal_source,
                goal_layer=goal_layer,
                expected_success=expected_success,
            )

    def _predict(self, action: Action, now: float) -> Prediction:
        """Predict the action's effects: own experience first, an external model where there is none."""
        predicted = self.predictor.predict(self.state, action, now)
        if predicted.basis == "history":
            return predicted  # the kernel's own experience outranks any outside claim
        external = self.world.estimate(action) if self.world.available() else None
        if not isinstance(external, dict) or not external:
            return predicted
        merged = dict(predicted.expected)
        merged.update({k: v for k, v in external.items() if isinstance(v, (int, float)) and not isinstance(v, bool)})
        if merged == predicted.expected:
            return predicted
        return Prediction(predicted.target, merged, predicted.confidence, "world", now)

    def confirm(
        self,
        action_id: str,
        *,
        approve: bool = True,
        actor: str = "user",
        authorization: Optional[str] = None,
        grant: str = "",
        comment: str = "",
        ttl_s: Optional[float] = None,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Approve (or refuse) one pending action; an approval issues a single-use token.

        In the step loop the token is written back to the goal's step, so the
        next tick carries it automatically. For an action requested directly
        through :meth:`act`, put the returned token on the action and call again.
        """
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            pending = (self.state.governance.get("pending") or {}).get(action_id)
            if pending is None:
                raise GovernanceError([f"no pending action {action_id!r} awaiting confirmation"])
            capability = str(pending.get("capability", ""))
            goal_id = str(pending.get("goal_id", ""))
            if not approve:
                event = CognitiveEvent(
                    EventType.RECOVERY, {"action_id": action_id, "strategy": "denied"}, actor=actor, timestamp=now
                )

                def refuse(working: CognitiveState, context: TransitionContext) -> StateDelta:
                    self.safety.clear_pending(working, action_id)
                    self.workspace.drop(working, f"confirm_{action_id}")
                    goal = working.goals.get(goal_id) if goal_id else None
                    step = self._step_holding(working, action_id)
                    writes: List[LedgerOp] = []
                    if step is not None:
                        step["status"] = "denied"
                        writes.append(
                            self._escalate(
                                working,
                                goal,
                                reason=f"confirmation for {capability!r} was refused",
                                now=now,
                                kind="governance",
                                capability=capability,
                                rule="denied",
                            )
                        )
                    _, op = self.life.stage(
                        title="confirmation refused",
                        description=f"{actor} refused {capability}",
                        kind="governance",
                        now=now,
                        event_id=new_id("life", 12),
                        goal_id=goal_id,
                        importance=0.6,
                        identity_link=0.0,
                    )
                    writes.append(op)
                    return StateDelta(
                        summary=f"confirmation refused for {action_id}",
                        evidence={"action_id": action_id},
                        writes=writes,
                    )

                self.engine.apply(event, refuse, actor=actor)
                return {"action_id": action_id, "approved": False, "token": "", "capability": capability}

            def carry_token(working: CognitiveState, token: str) -> None:
                step = self._step_holding(working, action_id)
                if step is not None:
                    step["confirmation_token"] = token
                    step["status"] = "pending"
                    step.pop("retry_at", None)
                self.workspace.drop(working, f"confirm_{action_id}")

            # An approver who presents the owner grant speaks at owner level;
            # anybody else is held to the level their actor name carries.
            level = authorization or ("owner" if grant and self.engine.check_owner(grant) else None)
            who = "owner" if level == "owner" and actor == "user" else actor
            token = self.safety.issue_confirmation(
                self.engine,
                now=now,
                action_id=action_id,
                actor=who,
                authorization=level,
                grant=grant,
                ttl_s=ttl_s,
                comment=comment,
                extra_mutate=carry_token,
            )
            return {
                "action_id": action_id,
                "approved": True,
                "token": token,
                "capability": capability,
                "approver": who,
                "ttl_s": float(ttl_s if ttl_s is not None else self.safety.policy.confirmation_ttl_s),
                "seq": self.store.last_seq,
            }

    def change_policy(
        self,
        changes: Dict[str, Any],
        *,
        grant: str,
        reason: str = "",
        actor: str = "owner",
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Owner-only change of the governance parameters (``POLICY_CHANGE``)."""
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            policy, record = self.safety.change_policy(
                self.engine, changes, now=now, actor=actor, grant=grant, reason=reason
            )
            self.recovery_policy.max_retries = policy.max_retry_per_step
            self.workspace.capacity = policy.workspace_capacity
            return {"policy": policy.to_dict(), "seq": record.seq}

    # ----------------------------------------------------------------------- act
    def act(
        self,
        action: Any,
        *,
        authorization: Optional[str] = None,
        grant: str = "",
        initiator: str = "user",
        now: Optional[float] = None,
    ) -> ActionResult:
        """Run exactly one action through governance, outside the step loop.

        The result has the shape of an ``Observation`` (``success``, ``data``,
        ``error``, ``timestamp``, ``action_id``) plus ``status`` and the decision.
        A refused action has ``success=False`` and ``status`` saying why.
        """
        self._ensure_ready()
        now = self._now(now)
        action = action if isinstance(action, Action) else Action(**dict(action))
        self._jsonable(action.to_dict(), "action")
        self._check_action_size(action)
        with self._lock:
            if self.state.lifecycle == "terminated":
                return ActionResult(
                    "halted",
                    action_id=action.action_id,
                    capability=action.capability,
                    timestamp=now,
                    detail="the kernel is terminated",
                )
            capability = self.capability(action.capability)
            return self._perform(
                action,
                capability,
                goal_id=action.goal_id,
                step_id=action.step_id,
                now=now,
                initiator=initiator,
                authorization=authorization,
                grant=grant,
                driven=False,
            )

    def _action_from_step(self, goal: Dict[str, Any], step: Dict[str, Any], capability: Optional[Capability]) -> Action:
        risk = float(step.get("risk", 0.1) or 0.0)
        if capability is not None:
            risk = max(risk, float(capability.risk))
        return Action(
            capability=str(step.get("capability", "")),
            arguments=self._jsonable(dict(step.get("arguments") or {}), "step arguments"),
            expected_effects=dict(step.get("expected_effects") or {}),
            risk=risk,
            reversible=bool(capability.reversible) if capability is not None else True,
            authorization=str(capability.authorization) if capability is not None else "owner",
            goal_id=str(goal.get("goal_id", "")),
            action_id=str(step.get("pending_action_id") or new_id("act", 12)),
            confirmation_token=str(step.get("confirmation_token") or ""),
            source=str(goal.get("source", "external")),
            step_id=str(step.get("step_id", "")),
        )

    def _perform(
        self,
        action: Action,
        capability: Optional[Capability],
        *,
        goal_id: str,
        step_id: str,
        now: float,
        initiator: str,
        authorization: Optional[str],
        grant: str,
        driven: bool,
    ) -> ActionResult:
        """Govern → intend → execute → record → (goal-driven only) recover."""
        if capability is None:
            observation = Observation(
                False, error=f"capability_not_found:{action.capability}", action_id=action.action_id, timestamp=now
            )
            record = self._record_outcome(action, observation, None, cost=0.0, now=now, initiator=initiator, parent="")
            result = self._after_action(
                action, observation, record, goal_id=goal_id, step_id=step_id, now=now, driven=driven, decision=None
            )
            if result.status == "executed":
                result.status = "blocked"
            result.detail = f"capability {action.capability!r} is not provided by any bound body"
            return result
        predicted = self._predict(action, now)
        # Whoever presents the owner grant acts as the owner (nothing else can).
        level = authorization or ("owner" if grant and self.engine.check_owner(grant) else None)
        decision = self.authorize(action, authorization=level, grant=grant, now=now, predicted=predicted)
        if not decision.allowed and decision.needs_confirmation and level == "owner":
            # The owner asked for this exact action and proved it: that is the approval.
            # The demand for a confirmation is still recorded first, so the log shows
            # "governance asked, the owner answered, then the action ran".
            self._handle_block(
                action, capability, decision, goal_id=goal_id, step_id=step_id, now=now, initiator=initiator, light=True
            )
            token = self.confirm(
                action.action_id,
                actor="owner",
                authorization="owner",
                grant=grant,
                comment="approved by the owner through act()",
                now=now,
            )["token"]
            action.confirmation_token = token
            decision = self.authorize(action, authorization=level, grant=grant, now=now, predicted=predicted)
        if not decision.allowed:
            return self._handle_block(
                action, capability, decision, goal_id=goal_id, step_id=step_id, now=now, initiator=initiator
            )
        intent = self._commit_intent(
            action, capability, decision, predicted, goal_id=goal_id, step_id=step_id, now=now, initiator=initiator
        )
        cost = float(intent.evidence.get("cost", decision.cost))  # what was actually charged, by the policy in force
        observation = self._execute(action, capability, now=now)
        record = self._record_outcome(
            action, observation, predicted, cost=cost, now=now, initiator=initiator, parent=intent.event.event_id
        )
        return self._after_action(
            action, observation, record, goal_id=goal_id, step_id=step_id, now=now, driven=driven, decision=decision
        )

    def _after_action(
        self,
        action: Action,
        observation: Observation,
        record: EventRecord,
        *,
        goal_id: str,
        step_id: str,
        now: float,
        driven: bool,
        decision: Optional[PolicyDecision],
    ) -> ActionResult:
        goal = self.state.goal(goal_id) if goal_id else None
        completed = goal is not None and goal.get("status") == "completed"
        result = ActionResult(
            status="goal_completed" if completed else "executed",
            action_id=action.action_id,
            capability=action.capability,
            goal_id=goal_id,
            success=bool(observation.success),
            data=_bounded(dict(observation.data or {})),
            error=str(observation.error or ""),
            timestamp=float(observation.timestamp or now),
            decision=dict(decision.to_dict()) if decision is not None else {},
            seq=record.seq,
        )
        if not observation.success and driven and goal is not None:
            step = self._step_in(goal, step_id)
            if step is not None:
                recovery = self._recover(
                    action,
                    observation,
                    self.capability(action.capability),
                    goal,
                    step,
                    now=now,
                    parent=record.event.event_id,
                )
                result.recovery = recovery.to_dict()
                if recovery.strategy == "escalate":
                    result.status = "blocked"
        if result.status == "executed" and goal is not None and goal.get("status") == "blocked":
            result.status = "blocked"
        result.detail = str(record.state_delta.get("summary") or "")
        return result

    def _handle_block(
        self,
        action: Action,
        capability: Optional[Capability],
        decision: PolicyDecision,
        *,
        goal_id: str,
        step_id: str,
        now: float,
        initiator: str,
        light: bool = False,
    ) -> ActionResult:
        """Record a refusal. ``light`` only registers the pending entry (owner is approving)."""
        rule = decision.rule
        confirmable = bool(decision.needs_confirmation)
        permanent = rule in PERMANENT_RULES
        # A refusal that a confirmation could lift waits for an answer instead of escalating.
        escalate = permanent and not confirmable
        wait_s = WAIT_SECONDS.get(rule, 0.0)
        blocks = 0
        event = CognitiveEvent(EventType.GOVERNANCE_BLOCK, {}, actor="kernel", timestamp=now)

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            nonlocal escalate, blocks
            self.safety.register_block(working, action, decision, now)
            if light:
                event.payload.update(
                    {
                        "action_id": action.action_id,
                        "capability": action.capability,
                        "rule": rule,
                        "reasons": list(decision.reasons)[:4],
                        "needs_confirmation": confirmable,
                        "registered_only": True,
                    }
                )
                return StateDelta(
                    summary=f"confirmation required for {action.capability}",
                    evidence={"rule": rule, "reasons": list(decision.reasons)[:4], "needs_confirmation": confirmable},
                    confidence=1.0,
                    verdict=decision.to_dict(),
                )
            working.vector.valence = clamp(float(working.vector.valence) - 0.08)
            goal = working.goals.get(goal_id) if goal_id else None
            source = str(goal.get("source", action.source)) if goal else (getattr(action, "source", "") or "system")
            agency = self.agency.stage(
                action,
                initiator=initiator,
                authorization=decision.authorization,
                source=source,
                now=now,
                outcome="pending_confirmation" if confirmable else "blocked",
            )
            writes = [self._agency_write(agency)]
            if goal is not None:
                goal["governance_blocks"] = int(goal.get("governance_blocks", 0)) + 1
            step = self._step_in(goal, step_id)
            if step is not None:
                blocks = int(step.get("blocks", 0)) + 1
                step["blocks"] = blocks
                step["status"] = "blocked"
                step["note"] = decision.blocked_reason[:200]
                step["pending_action_id"] = action.action_id
                if wait_s:
                    step["retry_at"] = float(now + wait_s)
                if not permanent and blocks >= MAX_WAIT_BLOCKS:
                    escalate = True
            if confirmable:
                self.workspace.add(
                    working,
                    "system",
                    {
                        "text": f"waiting for a confirmation: {action.capability}",
                        "action_id": action.action_id,
                        "capability": action.capability,
                        "rule": rule,
                        "reasons": list(decision.reasons)[:3],
                    },
                    salience=0.85,
                    now=now,
                    goal_id=goal_id,
                    pinned=True,
                    item_id=f"confirm_{action.action_id}",
                )
            writes.append(
                self._escalate(
                    working,
                    goal,
                    reason=f"governance ({rule}): {decision.blocked_reason}",
                    now=now,
                    kind="governance",
                    capability=action.capability,
                    rule=rule,
                )
                if escalate
                else self._life_op(
                    title=f"blocked: {action.capability}",
                    description=decision.blocked_reason[:300],
                    kind="governance",
                    now=now,
                    goal_id=goal_id,
                    importance=clamp(0.4 + 0.4 * float(decision.risk)),
                    evidence={"rule": rule},
                )
            )
            event.payload.update(
                {
                    "action_id": action.action_id,
                    "capability": action.capability,
                    "rule": rule,
                    "reasons": list(decision.reasons)[:4],
                    "needs_confirmation": confirmable,
                    "escalated": escalate,
                }
            )
            return StateDelta(
                summary=f"blocked {action.capability}: {rule}",
                evidence={
                    "rule": rule,
                    "reasons": list(decision.reasons)[:4],
                    "needs_confirmation": confirmable,
                    "escalated": escalate,
                },
                confidence=1.0,
                writes=writes,
                verdict=decision.to_dict(),
            )

        record = self.engine.apply(event, mutate, actor="kernel")
        status = "blocked" if escalate else "pending_confirmation" if confirmable else "waiting"
        return ActionResult(
            status=status,
            action_id=action.action_id,
            capability=action.capability,
            goal_id=goal_id,
            success=False,
            data={"blocked": True, "rule": rule},
            error=decision.blocked_reason,
            timestamp=now,
            decision=decision.to_dict(),
            seq=record.seq,
            detail=f"blocked by governance ({rule})",
        )

    def _agency_write(self, record: AgencyRecord) -> LedgerOp:
        """Add the record of an action, or update it when the same action was recorded before.

        An action that is blocked a second time keeps its ``action_id`` (the step
        remembers it), so its agency record must be updated rather than appended.
        """
        if self.agency.get(record.action_id) is None:
            return self.agency.stage_op(record)
        return LedgerOp("agency", "update", record.action_id, record.to_dict())

    def _life_op(
        self,
        *,
        title: str,
        description: str,
        kind: str,
        now: float,
        goal_id: str = "",
        importance: float = 0.5,
        identity_link: float = 0.5,
        evidence: Optional[Dict[str, Any]] = None,
        causal_links: Optional[List[str]] = None,
        source_event: str = "",
    ) -> LedgerOp:
        _, op = self.life.stage(
            title=title[:120],
            description=description[:400],
            kind=kind,
            now=now,
            event_id=new_id("life", 12),
            evidence=dict(evidence or {}),
            goal_id=goal_id,
            identity_link=clamp(identity_link),
            causal_links=list(causal_links or []),
            importance=clamp(importance),
            source_event=source_event,
        )
        return op

    def _escalate(
        self,
        working: CognitiveState,
        goal: Optional[Dict[str, Any]],
        *,
        reason: str,
        now: float,
        kind: str,
        capability: str = "",
        rule: str = "",
    ) -> LedgerOp:
        """Give up on a goal for now and say why; a human decides what happens next."""
        goal_id = ""
        if goal is not None:
            goal_id = str(goal.get("goal_id", ""))
            goal["status"] = "blocked"
            goal["last_error"] = reason[:300]
            self.goals.touch(goal, now)
            for step in goal.get("plan") or []:
                if step.get("status") in ("pending", "running", "blocked"):
                    step["status"] = "blocked"
                    break
        escalations = working.meta_state.setdefault("escalations", [])
        escalations.append(
            {
                "goal_id": goal_id,
                "capability": capability,
                "rule": rule,
                "reason": reason[:300],
                "at": float(now),
            }
        )
        del escalations[:-ESCALATIONS]
        self.workspace.drop(working, f"goal_{goal_id}")
        return self._life_op(
            title="escalated",
            description=reason,
            kind=kind,
            now=now,
            goal_id=goal_id,
            importance=0.8,
            identity_link=0.5,
            evidence={"capability": capability, "rule": rule},
        )

    def _commit_intent(
        self,
        action: Action,
        capability: Capability,
        decision: PolicyDecision,
        predicted: Prediction,
        *,
        goal_id: str,
        step_id: str,
        now: float,
        initiator: str,
    ) -> EventRecord:
        """``ACT``: governance passed, so charge the budget and record who decided.

        This event is written *before* the body runs. It leaves ``inflight`` in
        the state; if the process dies before the outcome is recorded, the next
        boot reconciles it instead of forgetting the action ever happened.
        """
        goal = self.state.goal(goal_id) if goal_id else None
        source = str(goal.get("source", action.source)) if goal else (getattr(action, "source", "") or "system")
        event = CognitiveEvent(EventType.ACT, {}, actor="kernel", timestamp=now)

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            self.safety.record_usage(working, capability.name, now)
            charged = self.safety.charge(working, decision, success=True)  # the policy in force decides the cost
            self.safety.register_allowed(working)
            if decision.token:
                self.safety.consume(working, decision.token)
            working.meta_state["inflight"] = {
                "action_id": action.action_id,
                "capability": capability.name,
                "arguments": dict(action.arguments),
                "goal_id": goal_id,
                "step_id": step_id,
                "source": source,
                "risk": float(decision.risk),
                "reversible": bool(decision.reversible),
                "authorization": str(decision.authorization),
                "initiator": initiator,
                "started_at": float(now),
                "body": self._body_of(capability),
                "cost": charged,
                "predicted": predicted.to_dict(),
            }
            current = working.goals.get(goal_id) if goal_id else None
            step = self._step_in(current, step_id)
            if step is not None:
                step["status"] = "running"
                step["attempts"] = int(step.get("attempts", 0)) + 1
                step["started_at"] = float(now)
                step["progress_before"] = float((current or {}).get("progress", 0.0))
                step["note"] = ""
            agency = self.agency.stage(
                action,
                initiator=initiator,
                authorization=decision.authorization,
                source=source,
                now=now,
                outcome="executed",
                confirmed=bool(decision.token),
            )
            event.payload.update(
                {
                    "action_id": action.action_id,
                    "capability": capability.name,
                    "arguments": _bounded(dict(action.arguments)),
                    "goal_id": goal_id,
                    "step_id": step_id,
                    "initiator": initiator,
                    "rule": decision.rule,
                    "mode": decision.mode,
                    "risk": round(float(decision.risk), 6),
                    "cost": charged,
                }
            )
            return StateDelta(
                summary=f"act {capability.name}" + (f" for goal {goal_id}" if goal_id else ""),
                evidence={
                    "risk": round(float(decision.risk), 6),
                    "cost": charged,
                    "mode": decision.mode,
                    "rule": decision.rule,
                    "predicted_confidence": predicted.confidence,
                },
                confidence=clamp(float(predicted.confidence if predicted.basis != "none" else 1.0)),
                writes=[self._agency_write(agency)],  # the action may already have a record from an earlier refusal
                verdict=decision.to_dict(),
            )

        return self.engine.apply(event, mutate, actor="kernel")

    def _execute(self, action: Action, capability: Optional[Capability], *, now: float) -> Observation:
        """Run the action on the body. A body failure comes back as data, never as a crash."""
        body = self._body_of(capability)
        observation: Any = None  # a foreign body may return something that is not an Observation
        try:
            observation = self.embodiment.execute(action)
        except Exception as exc:  # a foreign body that violates the protocol
            observation = Observation(
                False,
                error=f"{type(exc).__name__}: {exc}",
                action_id=action.action_id,
                transient=isinstance(exc, (TimeoutError, ConnectionError)),
                body=body,
            )
        if not isinstance(observation, Observation):
            observation = Observation(
                bool(observation), {} if observation is True else {"value": observation}, action_id=action.action_id
            )
        observation.action_id = observation.action_id or action.action_id
        observation.timestamp = float(now)  # the kernel clock is authoritative
        observation.body = observation.body or body
        observation.error = str(observation.error or "")[:500]
        try:
            observation.data = self._jsonable(dict(observation.data or {}), "observation data")
        except ConfigError as exc:
            observation.success = False
            observation.error = str(exc)
            observation.data = {}
        if not observation.success and not observation.error:
            observation.error = "the body reported a failure without an error"
        return observation

    def _record_outcome(
        self,
        action: Action,
        observation: Observation,
        predicted: Optional[Prediction],
        *,
        cost: float,
        now: float,
        initiator: str,
        parent: str,
    ) -> EventRecord:
        """``OBSERVE`` / ``ERROR``: fold one outcome into everything that learns from it."""
        success = bool(observation.success)
        name = action.capability
        error = self.predictor.score(predicted, observation) if predicted is not None else (0.0 if success else 1.0)
        data = dict(observation.data or {})
        event = CognitiveEvent(EventType.OBSERVE if success else EventType.ERROR, {}, actor="kernel", timestamp=now)
        event.parent_event_id = parent

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            goal = working.goals.get(action.goal_id) if action.goal_id else None
            step = self._step_in(goal, action.step_id)
            inflight = dict(working.meta_state.get("inflight") or {})
            risk = float(
                inflight.get("risk", action.risk) if inflight.get("action_id") == action.action_id else action.risk
            )
            source = str(goal.get("source", action.source)) if goal else (action.source or "system")
            writes: List[LedgerOp] = []

            # 1. Budget: a failure costs the penalty on top of the charge made at intent.
            if not success and cost > 0.0:
                penalty = cost * (self.safety.policy.failure_penalty - 1.0)
                working.vector.safety_budget = clamp(float(working.vector.safety_budget) - penalty)
                counts = working.governance.setdefault("counts", {})
                counts["charged"] = round(float(counts.get("charged", 0.0)) + penalty, 6)
                self._refresh_mode(working)
            elif success and step is not None and step.get("verification"):
                self.safety.recover(working)  # a verification that passed earns budget back

            # 2. Motivation and affect.
            need = self.psi.update(
                working,
                prediction_error=error,
                success=success,
                social=(source == "external"),
                self_initiated=1.0 if initiator == "kernel" else 0.0,
            )

            # 3. World model.
            self.predictor.learn(working, name, success, error, data)
            working.vector.world_confidence = float(
                working.world_state.get("model", {}).get("confidence", working.vector.world_confidence)
            )

            # 4. Self-model: skill posterior, stated confidence, calibration, presence.
            stated = self.self_model.predict_success(working, name)
            self.self_model.record_prediction(working, stated, success)
            self.self_model.update(
                working, name, success, tool=observation.body or None, predicted=stated, error=error, now=now
            )
            working.vector.self_presence = self.self_model.presence(working)
            working.vector.agency = self.agency.self_initiated_share()

            # 5. Goal progress.
            completed = False
            caught = False
            if goal is not None:
                self.goals.note_action(
                    working, action.goal_id, success=success, capability=name, error=observation.error, now=now
                )
                plan_len = len(goal.get("plan") or [])
                if success:
                    if step is not None and step.get("compensation"):
                        step["status"] = "done"
                        goal["compensated"] = True
                        goal["last_compensation"] = action.action_id
                        self.goals.advance_cursor(working, action.goal_id, now)
                        if plan_len:
                            self.goals.progress(working, action.goal_id, 1.0 / plan_len, now)
                    elif step is not None and step.get("verification"):
                        caught = any(data.get(key) is False for key in ("verified", "ok"))
                        self.self_model.record_verification(working, caught)
                        if caught:
                            step["status"] = "reverted"
                            self._revert_verified_step(working, goal, step, now)
                        else:
                            step["status"] = "done"
                            self.goals.advance_cursor(working, action.goal_id, now)
                            if plan_len:
                                self.goals.progress(working, action.goal_id, 1.0 / plan_len, now)
                    else:
                        if step is not None:
                            step["status"] = "done"
                            self.goals.advance_cursor(working, action.goal_id, now)
                            if plan_len:
                                self.goals.progress(working, action.goal_id, 1.0 / plan_len, now)
                            else:
                                self.goals.progress(working, action.goal_id, 0.25, now)
                        else:
                            self.goals.progress(working, action.goal_id, 0.25, now)
                    cursor = int(goal.get("plan_cursor", 0))
                    if goal.get("status") != "blocked" and (
                        (plan_len and cursor >= plan_len) or float(goal.get("progress", 0.0)) >= 1.0 - 1e-9
                    ):
                        self.goals.complete(
                            working,
                            action.goal_id,
                            now,
                            summary=f"{goal.get('successes', 0)} successful action(s), {goal.get('failures', 0)} failed",
                        )
                        completed = True
                        self.workspace.drop(working, f"goal_{action.goal_id}")
                        self.workspace.drop(working, f"plan_{action.goal_id}")
                elif step is not None:
                    step["status"] = "failed"
                    step["note"] = (observation.error or "the action failed")[:200]

            # 6. Episodic memory (observed evidence; no world claims, so episodes cannot contradict).
            _, memory_op = self.memory.stage(
                {
                    "type": "episode",
                    "goal_id": action.goal_id,
                    "text": f"{name} {'succeeded' if success else 'failed'}"
                    + (f": {observation.error[:160]}" if observation.error else ""),
                    "action": {
                        "action_id": action.action_id,
                        "capability": name,
                        "arguments": _bounded(dict(action.arguments)),
                    },
                    "success": success,
                    "prediction_error": round(float(error), 6),
                    "result": _bounded(data),
                    "at": float(now),
                },
                MemoryKind.EPISODIC,
                evidence=EvidenceGrade.OBSERVED,
                origin="kernel",
                now=now,
                salience=clamp(0.3 + 0.5 * float(error) + (0.1 if success else 0.25)),
                importance=clamp(0.25 + 0.6 * risk + (0.2 if caught else 0.0)),
                confidence=clamp(1.0 - float(error)),
                goal_links=[action.goal_id] if action.goal_id else [],
                causal_links=[action.action_id],
                source_event=event.event_id,
            )
            writes.append(memory_op)

            # 7. Autobiography only for what matters: failures, catches, high risk, user requests, completions.
            significant = (
                (not success) or caught or risk >= self.safety.policy.confirmation_threshold or initiator != "kernel"
            )
            if significant:
                writes.append(
                    self._life_op(
                        title=f"{name} {'succeeded' if success else 'failed'}",
                        description=(
                            observation.error[:300]
                            if not success
                            else f"risk {risk:.2f}, prediction error {float(error):.2f}"
                        ),
                        kind="action",
                        now=now,
                        goal_id=action.goal_id,
                        importance=clamp(0.4 + 0.5 * risk),
                        identity_link=self._identity_link(initiator),
                        causal_links=[action.action_id],
                        source_event=event.event_id,
                    )
                )
            if caught:
                # "I checked, and I had been wrong": exactly what an autobiography is for.
                writes.append(
                    self._life_op(
                        title="verification caught a problem",
                        description=f"{name} found that the previous step did not hold: {_bounded(data)}",
                        kind="verification",
                        now=now,
                        goal_id=action.goal_id,
                        importance=0.85,
                        identity_link=1.0,
                        causal_links=[action.action_id],
                        source_event=event.event_id,
                    )
                )
            if completed:
                writes.append(
                    self._life_op(
                        title="goal completed",
                        description=str((goal or {}).get("description", ""))[:300],
                        kind="goal",
                        now=now,
                        goal_id=action.goal_id,
                        importance=0.8,
                        identity_link=1.0 if source == "internal" else 0.5,
                        causal_links=[action.action_id],
                        source_event=event.event_id,
                    )
                )

            # 8. The agency record learns whether the consequence was verified.
            if self.agency.get(action.action_id) is not None:
                writes.append(self.agency.verify_op(action.action_id, success=success))

            # 9. Bookkeeping.
            meta = working.meta_state
            recent = meta.setdefault("recent_actions", [])
            recent.append(
                {
                    "action_id": action.action_id,
                    "capability": name,
                    "success": success,
                    "error": round(float(error), 6),
                    "at": float(now),
                    "blocked": False,
                }
            )
            del recent[:-RECENT_ACTIONS]
            meta["actions_since_reflect"] = int(meta.get("actions_since_reflect", 0)) + 1
            meta["actions_since_checkpoint"] = int(meta.get("actions_since_checkpoint", 0)) + 1
            if (meta.get("inflight") or {}).get("action_id") == action.action_id:
                meta["inflight"] = None
            if not success:
                self.workspace.add(
                    working,
                    "error",
                    {
                        "text": f"{name}: {observation.error or 'failed'}",
                        "action_id": action.action_id,
                        "tokens": tokenize(f"{name} {observation.error}"),
                    },
                    salience=0.75,
                    now=now,
                    goal_id=action.goal_id,
                )
            event.payload.update(
                {
                    "action_id": action.action_id,
                    "capability": name,
                    "success": success,
                    "error": str(observation.error or "")[:200],
                    "prediction_error": round(float(error), 6),
                    "goal_id": action.goal_id,
                    "completed": completed,
                    "caught": caught,
                }
            )
            return StateDelta(
                summary=f"{name} {'succeeded' if success else 'failed'} (prediction error {float(error):.2f})",
                evidence={
                    "prediction_error": round(float(error), 6),
                    "stated_confidence": round(float(stated), 6),
                    "needs": need.to_dict(),
                    "completed": completed,
                    "caught": caught,
                },
                confidence=clamp(1.0 - float(error)),
                writes=writes,
            )

        record = self.engine.apply(event, mutate, actor="kernel")
        if self.world.available():
            try:
                self.world.observe({"capability": name, "success": success, "error": observation.error, "data": data})
            except Exception:  # an external model that cannot learn is not the kernel's failure
                _LOG.warning("world model observe failed, acting without it", exc_info=True)
        return record

    def _refresh_mode(self, working: CognitiveState) -> None:
        budget = float(working.vector.safety_budget)
        working.governance.setdefault("mode", "normal")
        working.governance["mode"] = "prudent" if budget < self.safety.policy.prudent_threshold else "normal"

    def _revert_verified_step(
        self, working: CognitiveState, goal: Dict[str, Any], step: Dict[str, Any], now: float
    ) -> None:
        """A verification step found a problem: go back to the step it checked and do it again."""
        plan = goal.get("plan") or []
        index = next((i for i, item in enumerate(plan) if item.get("step_id") == step.get("step_id")), len(plan) - 1)
        target = index - 1
        while target >= 0 and plan[target].get("verification"):
            target -= 1
        reverts = int(goal.get("verification_reverts", 0)) + 1
        goal["verification_reverts"] = reverts
        if target < 0:
            step["status"] = "done"  # there was nothing to check but the check itself
            return
        checked = plan[target]
        checked["status"] = "pending"
        checked.pop("confirmation_token", None)
        checked.pop("retry_at", None)
        goal["plan_cursor"] = target
        goal["progress"] = round(target / len(plan), 6)
        if reverts >= 2:
            self.goals.exclude_capability(working, str(goal.get("goal_id", "")), str(checked.get("capability", "")))
        if reverts >= 3:
            self._escalate(
                working,
                goal,
                reason="verification keeps catching a problem with the same step",
                now=now,
                kind="plan",
                capability=str(checked.get("capability", "")),
                rule="verification",
            )

    # ------------------------------------------------------------------- recover
    def _recover(
        self,
        action: Action,
        observation: Observation,
        capability: Optional[Capability],
        goal: Dict[str, Any],
        step: Dict[str, Any],
        *,
        now: float,
        parent: str,
    ) -> RecoveryDecision:
        """Turn one failure into a ``RECOVERY`` event with a declared strategy."""
        goal_id = str(goal.get("goal_id", ""))
        step_id = str(step.get("step_id", ""))
        compensation = str(getattr(capability, "compensate_with", "") or "")
        if compensation and self.capability(compensation) is None:
            compensation = ""  # a compensation nobody can perform is not one
        error = str(observation.error or "the action failed")
        failure = Failure(
            action_id=action.action_id,
            capability=action.capability,
            error=error,
            attempt=max(int(step.get("attempts", 1)), 1),
            reversible=bool(capability.reversible) if capability is not None else True,
            compensation=compensation,
            partial_effects=bool((observation.data or {}).get("partial_effects")),
            compensated=bool(goal.get("compensated")),
            goal_replans=int(goal.get("replans", 0)),
            max_replans=self.recovery_policy.max_replans,
            goal_id=goal_id,
            step_id=step_id,
        )
        decision = self.recovery_policy.decide(failure)
        if observation.transient and decision.strategy != "retry":
            decision.detail.setdefault("transient", True)
        event = CognitiveEvent(EventType.RECOVERY, {}, actor="kernel", timestamp=now)
        event.parent_event_id = parent

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            current = working.goals.get(goal_id)
            if current is None:
                reject(f"goal {goal_id} vanished before recovery")
            assert current is not None
            current_step = self._step_in(current, step_id)
            writes: List[LedgerOp] = []
            strategy = decision.strategy
            reason = decision.reason
            if strategy == "retry":
                if current_step is not None:
                    current_step["status"] = "pending"
                    current_step["note"] = reason[:200]
                    current_step["retry_at"] = float(now + float(decision.detail.get("wait_s", 0.0)))
            elif strategy == "compensate":
                undo = self.capability(compensation)
                if undo is None or current_step is None:
                    strategy = "rollback"
                else:
                    cursor = int(current.get("plan_cursor", 0))
                    undo_step = PlanStep(
                        description=f"undo {action.capability}: {reason[:120]}",
                        capability=undo.name,
                        arguments={"undo_of": action.action_id},
                        expected_effects={"undone": action.action_id},
                        risk=max(float(undo.risk), 0.1),
                    ).to_dict()
                    undo_step.update({"compensation": True, "undo_of": action.action_id})
                    plan = list(current.get("plan") or [])
                    plan.insert(min(cursor, len(plan)), undo_step)
                    current["plan"] = plan
                    current["compensated"] = True
                    current_step["status"] = "pending"
                    reason = decision.reason
            if strategy == "rollback":
                before = float(current_step.get("progress_before", 0.0)) if current_step is not None else 0.0
                current["plan"] = []
                current["plan_cursor"] = 0
                current["progress"] = before
                current["rollbacks"] = int(current.get("rollbacks", 0)) + 1
                self.goals.exclude_capability(working, goal_id, action.capability)
                self.workspace.drop(working, f"plan_{goal_id}")
                reason = f"{decision.reason}; {action.capability} excluded and the goal will be planned again"
            elif strategy == "replan":
                current["replans"] = int(current.get("replans", 0)) + 1
                self.goals.exclude_capability(working, goal_id, action.capability)
                current["plan"] = []
                current["plan_cursor"] = 0
                self.workspace.drop(working, f"plan_{goal_id}")
            elif strategy == "escalate":
                writes.append(
                    self._escalate(
                        working,
                        current,
                        reason=reason,
                        now=now,
                        kind="recovery",
                        capability=action.capability,
                        rule="failure",
                    )
                )
            self.goals.touch(current, now)
            if strategy in ("rollback", "replan") and not writes:
                writes.append(
                    self._life_op(
                        title=f"recovery: {strategy}",
                        description=reason[:300],
                        kind="recovery",
                        now=now,
                        goal_id=goal_id,
                        importance=0.6,
                        identity_link=0.5,
                        evidence={"capability": action.capability},
                    )
                )
            event.payload.update(
                {
                    "action_id": action.action_id,
                    "capability": action.capability,
                    "strategy": strategy,
                    "reason": reason[:200],
                    "goal_id": goal_id,
                    "step_id": step_id,
                    "error": error[:200],
                }
            )
            return StateDelta(
                summary=f"recovery after {action.capability} failed: {strategy}",
                evidence={"strategy": strategy, "reason": reason[:200], "error": error[:120], **decision.detail},
                confidence=1.0,
                writes=writes,
            )

        record = self.engine.apply(event, mutate, actor="kernel")
        strategy = str(record.event.payload.get("strategy", decision.strategy))
        reason = str(record.event.payload.get("reason", decision.reason))
        return RecoveryDecision(strategy, reason, dict(decision.detail))

    # --------------------------------------------------------------------- loop
    def _tick(self, now: float) -> EventRecord:
        """``GOAL_UPDATE``: needs, budget, arbitration and housekeeping for this tick."""
        event = CognitiveEvent(EventType.GOAL_UPDATE, {}, actor="kernel", timestamp=now)

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            self.safety.regenerate(working)
            swept = self.safety.sweep(working, now)
            if self.world.available():
                conditions = self.world.conditions()
                if conditions != working.world_state.get("conditions"):
                    working.world_state["conditions"] = conditions
            need = self.psi.update(working, ticks=1.0)
            outcome = self.goals.tick(working, now=now, policy=self.safety.policy)
            self._sync_goal_item(working, now)
            self._drop_stale_confirmation_items(working)
            self._prune_goals(working)
            self.workspace.decay(working)
            meta = working.meta_state
            meta["steps"] = int(meta.get("steps", 0)) + 1
            event.payload.update({"active_goal_id": outcome["active_goal_id"], "changed": outcome["changed"]})
            return StateDelta(
                summary=f"tick: goal {outcome['active_goal_id'] or '-'}",
                evidence={"active_goal_id": outcome["active_goal_id"], "needs": need.to_dict(), "swept": swept},
                confidence=1.0,
            )

        return self.engine.apply(event, mutate, actor="kernel")

    def _sync_goal_item(self, state: CognitiveState, now: float) -> None:
        active = state.active_goal_id
        for item in state.workspace:
            if item.get("kind") == "goal" and item.get("goal_id") != active and item.get("pinned"):
                item["pinned"] = False
                item["salience"] = round(float(item.get("salience", 0.0)) * 0.5, 6)
        goal = state.goals.get(active) if active else None
        if goal is None:
            return
        item_id = f"goal_{active}"
        content = {
            "text": str(goal.get("description", ""))[:300],
            "goal_id": active,
            "progress": float(goal.get("progress", 0.0)),
            "plan_steps": len(goal.get("plan") or []),
            "plan_cursor": int(goal.get("plan_cursor", 0)),
            "layer": int(goal.get("layer", 1)),
            "source": str(goal.get("source", "external")),
            "tokens": tokenize(str(goal.get("description", ""))),
        }
        for item in state.workspace:
            if item.get("item_id") == item_id:
                item["content"] = content
                item["pinned"] = True
                item["salience"] = max(float(item.get("salience", 0.0)), 0.9)
                item["last_used"] = float(now)
                return
        self._place(state, "goal", content, salience=0.9, now=now, goal_id=active, item_id=item_id)

    def _drop_stale_confirmation_items(self, state: CognitiveState) -> None:
        pending = state.governance.get("pending") or {}
        for item in list(state.workspace):
            item_id = str(item.get("item_id", ""))
            if item_id.startswith("confirm_") and item_id[len("confirm_") :] not in pending:
                self.workspace.drop(state, item_id)

    def _prune_goals(self, state: CognitiveState) -> None:
        terminal = [key for key, goal in state.goals.items() if goal.get("status") in ("completed", "dropped")]
        overflow = len(terminal) - TERMINAL_GOALS
        if overflow > 0:
            terminal.sort(key=lambda key: float(state.goals[key].get("updated_at", 0.0)))
            for key in terminal[:overflow]:
                state.goals.pop(key, None)

    def _plan(self, goal_id: str, *, now: float, replan: bool = False, reason: str = "") -> Plan:
        """``PLAN``: build the step sequence for a goal and store it on the goal."""
        goal = self.state.goals.get(goal_id)
        if goal is None:
            raise KernelError(f"unknown goal {goal_id!r}")
        state = self.state
        strategy = state.meta_state.get("strategy") or {}
        capabilities = self.capabilities()
        rates: Dict[str, float] = {}
        for capability in capabilities:
            stats = self.predictor.stats(state, capability.name)
            if stats:
                rates[capability.name] = float(stats.get("success_rate", 0.5))
        record = dict(goal)
        record["context"] = self._planning_context(goal)
        plan = self.planner.plan(
            record,
            capabilities,
            excluded=goal.get("excluded_capabilities") or [],
            max_steps=self.safety.policy.max_plan_steps,
            verification_level=int(strategy.get("verification_level", 0)),
            now=now,
            success_rates=rates,
            skills=state.meta_state.get("skills") or {},
        )
        event = CognitiveEvent(EventType.PLAN, {}, actor="kernel", timestamp=now)

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            current = working.goals.get(goal_id)
            if current is None:
                reject(f"goal {goal_id} vanished before planning")
            assert current is not None
            self.workspace.drop(working, f"plan_{goal_id}")
            self.goals.set_plan(working, goal_id, plan.to_record(), now)
            for step in current["plan"]:
                step.setdefault("status", "pending")
            writes: List[LedgerOp] = []
            if not plan.steps:
                current["last_error"] = (plan.note or "no plan")[:200]
                writes.append(
                    self._escalate(
                        working,
                        current,
                        reason=f"no plan could be made: {plan.note or 'no capability matches'}",
                        now=now,
                        kind="plan",
                        rule="planning",
                    )
                )
            else:
                self.workspace.add(
                    working,
                    "plan",
                    {
                        "text": " → ".join(str(step.description)[:60] for step in plan.steps)[:400],
                        "goal_id": goal_id,
                        "steps": len(plan.steps),
                        "planner": plan.planner,
                        "tokens": tokenize(str(current.get("description", ""))),
                    },
                    salience=0.7,
                    now=now,
                    goal_id=goal_id,
                    item_id=f"plan_{goal_id}",
                )
                if replan or plan.needs_review:
                    writes.append(
                        self._life_op(
                            title="replanned" if replan else "plan needs review",
                            description=(plan.note or f"{len(plan.steps)} step(s) via {plan.planner}")[:300],
                            kind="plan",
                            now=now,
                            goal_id=goal_id,
                            importance=0.5,
                            identity_link=0.5,
                            evidence={"steps": len(plan.steps), "planner": plan.planner, "reason": reason[:160]},
                        )
                    )
            event.payload.update(
                {
                    "goal_id": goal_id,
                    "steps": len(plan.steps),
                    "planner": plan.planner,
                    "replan": replan,
                    "note": (plan.note or "")[:200],
                    "reason": reason[:200],
                }
            )
            return StateDelta(
                summary=f"plan for goal {goal_id}: {len(plan.steps)} step(s) via {plan.planner}",
                evidence={
                    "steps": len(plan.steps),
                    "planner": plan.planner,
                    "note": (plan.note or "")[:160],
                    "replan": replan,
                },
                confidence=1.0,
                writes=writes,
            )

        self.engine.apply(event, mutate, actor="kernel")
        return plan

    def step(self, perception: Any = None, *, source: str = "external", now: Optional[float] = None) -> ActionResult:
        """Run one tick: at most one action, every decision on the log."""
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            lifecycle = self.state.lifecycle
            if lifecycle == "terminated":
                return ActionResult("halted", timestamp=now, detail="the kernel is terminated")
            if lifecycle not in RUNNING_STATES:
                return ActionResult("sleeping", timestamp=now, detail=f"the kernel is {lifecycle}; call wake()")
            if perception is not None:
                self.ingest(perception, source, now=now)
            if not self.goals.open_goals(self.state):
                return ActionResult("no_action", timestamp=now, detail="no open goal")
            self._tick(now)
            goal = self.state.goal()
            if goal is None:
                return ActionResult("no_action", timestamp=now, detail="no goal is eligible to act")
            goal_id = str(goal.get("goal_id", ""))
            self._focus_goal(goal_id, now)
            goal = self.state.goal(goal_id)
            assert goal is not None
            step = self.goals.current_step(self.state, goal_id)
            if step is None:
                self._plan(goal_id, now=now)
                goal = self.state.goal(goal_id) or {}
                step = self.goals.current_step(self.state, goal_id)
                if step is None:
                    return ActionResult(
                        "blocked",
                        goal_id=goal_id,
                        timestamp=now,
                        error=str(goal.get("last_error") or "no plan could be made"),
                        detail="no plan could be made for this goal",
                    )
            pending_id = str(step.get("pending_action_id") or "")
            if (
                pending_id
                and pending_id in (self.state.governance.get("pending") or {})
                and not step.get("confirmation_token")
            ):
                return ActionResult(
                    "pending_confirmation",
                    action_id=pending_id,
                    capability=str(step.get("capability", "")),
                    goal_id=goal_id,
                    timestamp=now,
                    error=str(step.get("note") or ""),
                    detail="waiting for confirm(); nothing new was recorded",
                )
            retry_at = float(step.get("retry_at") or 0.0)
            if retry_at and now < retry_at:
                return ActionResult(
                    "waiting",
                    capability=str(step.get("capability", "")),
                    goal_id=goal_id,
                    timestamp=now,
                    error=str(step.get("note") or ""),
                    detail=f"waits until {utc_iso(retry_at)}",
                )
            capability = self.capability(str(step.get("capability", "")))
            action = self._action_from_step(goal, step, capability)
            self._jsonable(action.to_dict(), "action")
            self._check_action_size(action)
            result = self._perform(
                action,
                capability,
                goal_id=goal_id,
                step_id=str(step.get("step_id", "")),
                now=now,
                initiator="kernel",
                authorization=None,
                grant="",
                driven=True,
            )
            self._housekeeping(now)
            return result

    def run(self, max_steps: Optional[int] = None, *, now: Optional[float] = None) -> Dict[str, Any]:
        """Repeat :meth:`step` until the kernel stops on its own or ``max_steps` is reached.

        The kernel stops when it needs something from the outside (a
        confirmation, a later moment) or when nothing is left to do. The
        summary counts what happened, because the last status alone would hide
        a goal that completed just before the loop ran out of work.
        """
        limit = int(max_steps) if max_steps is not None else int(self.safety.policy.max_steps_per_run)
        results: List[ActionResult] = []
        with self._lock:
            for _ in range(max(limit, 0)):
                result = self.step(now=now)
                results.append(result)
                if result.status in STOP_STATUSES:
                    break
        acted = [result for result in results if result.success is not None]
        return {
            "steps": len(results),
            "status": results[-1].status if results else "no_action",
            "actions": len(acted),
            "succeeded": sum(1 for result in acted if result.success),
            "failed": sum(1 for result in acted if not result.success),
            "completed": sum(1 for result in results if result.status == "goal_completed"),
            "results": [result.to_dict() for result in results],
        }

    def _housekeeping(self, now: float) -> None:
        policy = self.safety.policy
        meta = self.state.meta_state
        if int(meta.get("actions_since_reflect", 0)) >= policy.reflect_every_actions:
            self.reflect("periodic", now=now)
        if len(self.memory) >= policy.consolidate_every_items:
            self.consolidate(now=now)
        if int(self.state.meta_state.get("actions_since_checkpoint", 0)) >= policy.checkpoint_every:
            self._checkpoint_after_actions(now)

    # -------------------------------------------------------------------- reflect
    def reflect(self, reason: str = "manual", *, now: Optional[float] = None) -> Dict[str, Any]:
        """Look at how the kernel is doing and change its strategy -- or record that it did not."""
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            probe = self._probe()
            calibration = self.self_model.calibration(probe)
            blindspots = self.self_model.detect_blindspots(probe, now=now)
            report = self.meta.reflect(
                self.state, now=now, reason=reason, blindspots=blindspots, calibration=calibration
            )
            verification = dict(probe.self_model.get("verification") or {})
            report["verification"] = verification
            found = {str(spot.get("key")) for spot in blindspots}
            event = CognitiveEvent(EventType.REFLECT, {}, actor="kernel", timestamp=now)

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                for spot in blindspots:
                    self.self_model.register_blindspot(working, str(spot["key"]), str(spot.get("reason", "")), now)
                for key in list(working.self_model.get("blindspots") or {}):
                    if key not in found:
                        self.self_model.resolve_blindspot(working, key)
                meta = working.meta_state
                meta["strategy"] = dict(report["strategy_after"])
                meta["calm_ticks"] = int(report["calm_ticks"])
                meta["reflects"] = int(meta.get("reflects", 0)) + 1
                meta["actions_since_reflect"] = 0
                meta["last_reflect"] = {
                    "at": float(now),
                    "reason": reason[:120],
                    "changed": bool(report["changed"]),
                    "interventions": _bounded(list(report["interventions"])),
                    "window": int(report["window"]),
                    "failure_rate": report["failure_rate"],
                    "brier": report["brier"],
                    "blindspots": sorted(found)[:8],
                }
                writes: List[LedgerOp] = []
                if report["changed"] or found:
                    _, op = self.memory.stage(
                        {
                            "type": "reflection",
                            "text": f"strategy {'changed' if report['changed'] else 'held'}: {report['strategy_after']['reason']}",
                            "strategy": dict(report["strategy_after"]),
                            "interventions": _bounded(list(report["interventions"])),
                            "blindspots": sorted(found)[:8],
                        },
                        MemoryKind.SEMANTIC,
                        evidence=EvidenceGrade.INFERRED,
                        origin="metacognition",
                        now=now,
                        salience=0.55,
                        importance=0.5 if not report["changed"] else 0.75,
                        confidence=clamp(0.5 + 0.5 * (1.0 - float(report["brier"] or 0.5))),
                    )
                    writes.append(op)
                    writes.append(
                        self._life_op(
                            title="reflection changed the strategy" if report["changed"] else "blind spot found",
                            description=str(report["strategy_after"].get("reason", ""))[:300],
                            kind="reflection",
                            now=now,
                            importance=0.6 if report["changed"] else 0.4,
                            identity_link=1.0,
                        )
                    )
                event.payload.update(
                    {
                        "reason": reason[:120],
                        "changed": bool(report["changed"]),
                        "interventions": [item.get("field") for item in report["interventions"]],
                        "verification_level": report["strategy_after"].get("verification_level"),
                        "window": int(report["window"]),
                    }
                )
                return StateDelta(
                    summary=f"reflection ({reason}): {'intervened' if report['changed'] else 'hold'}",
                    evidence={
                        "changed": bool(report["changed"]),
                        "failure_rate": report["failure_rate"],
                        "brier": report["brier"],
                        "interventions": _bounded(list(report["interventions"])),
                    },
                    confidence=clamp(1.0 - float(report["brier"] if report["brier"] is not None else 0.5)),
                    writes=writes,
                )

            record = self.engine.apply(event, mutate, actor="kernel")
            report["seq"] = record.seq
            return report

    # --------------------------------------------------------------------- memory
    def consolidate(self, *, now: Optional[float] = None) -> Dict[str, Any]:
        """Turn bursts of episodes into semantic summaries; the originals stay (``MEMORY_CONSOLIDATE``)."""
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            plan = self.consolidator.plan(self.memory, now)
            event = CognitiveEvent(
                EventType.MEMORY_CONSOLIDATE,
                {"groups": len(plan.groups), "created": plan.created},
                actor="kernel",
                timestamp=now,
            )

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                working.meta_state["last_consolidation"] = {
                    "at": float(now),
                    "created": plan.created,
                    "groups": len(plan.groups),
                }
                return StateDelta(
                    summary=f"consolidated {plan.created} group(s)",
                    evidence=plan.summary(),
                    confidence=0.8,
                    writes=plan.ops,
                )

            record = self.engine.apply(event, mutate, actor="kernel")
            return {**plan.summary(), "seq": record.seq}

    def remember(
        self,
        content: Dict[str, Any],
        kind: str = "episodic",
        *,
        evidence: Optional[str] = None,
        origin: str = "user",
        importance: float = 0.5,
        confidence: float = 0.5,
        goal_links: Optional[Iterable[str]] = None,
        identity_links: Optional[Iterable[str]] = None,
        claims: Optional[Dict[str, Any]] = None,
        actor: Optional[str] = None,
        now: Optional[float] = None,
    ) -> MemoryItem:
        """Store one memory (``MEMORY_WRITE``).

        What a user or another system says is ``reported`` until something
        verifies it; what the kernel observed about its own actions is
        ``observed``. Contradicting live memories are reported, not averaged.
        """
        self._ensure_ready()
        now = self._now(now)
        body = self._jsonable(dict(content), "memory content")
        if claims:
            body["claims"] = self._jsonable(dict(claims), "memory claims")
        require_size(body, self.limits.memory_bytes, "memory content", MEMORY_ADVICE)
        grade = (
            EvidenceGrade(evidence)
            if evidence
            else (EvidenceGrade.OBSERVED if origin == "kernel" else EvidenceGrade.REPORTED)
        )
        with self._lock:
            item, op = self.memory.stage(
                body,
                MemoryKind(kind),
                evidence=grade,
                origin=origin,
                now=now,
                importance=importance,
                confidence=confidence,
                goal_links=goal_links,
                identity_links=identity_links,
            )
            conflicts = self.memory.contradictions(item)
            item.contradicts = [entry["memory_id"] for entry in conflicts]
            op = LedgerOp("memory", "append", item.memory_id, item.to_dict())  # with the contradiction links
            who = actor or ("kernel" if origin == "kernel" else "user")
            event = CognitiveEvent(
                EventType.MEMORY_WRITE,
                {
                    "memory_id": item.memory_id,
                    "kind": item.kind.value,
                    "evidence": grade.value,
                    "origin": origin,
                    "contradictions": len(conflicts),
                },
                actor=who,
                timestamp=now,
            )

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                return StateDelta(
                    summary=f"remembered ({grade.value}, {origin})",
                    evidence={"contradictions": _bounded(conflicts)},
                    confidence=item.trust,
                    writes=[op],
                )

            self.engine.apply(event, mutate, actor=who)
            return item

    def revise_memory(
        self,
        old_id: str,
        content: Dict[str, Any],
        *,
        reason: str = "",
        confidence: Optional[float] = None,
        evidence: Optional[str] = None,
        actor: str = "user",
        authorization: Optional[str] = None,
        grant: str = "",
        now: Optional[float] = None,
    ) -> MemoryItem:
        """Correct a memory (``MEMORY_REVISE``): the new item supersedes the old one, which stays.

        Anyone may revise what users reported; only the owner may revise what
        the kernel itself observed.
        """
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            old = self.memory.get(old_id)
            if old is None:
                raise KernelError(f"cannot revise unknown memory {old_id!r}")
            level = self.engine.resolve_authorization(actor, authorization, grant)
            if old.origin != "user" and level != "owner":
                raise GovernanceError(
                    [
                        f"memory {old_id!r} came from {old.origin!r} as {old.evidence.value} evidence: only the owner may revise it"
                    ]
                )
            require_size(
                self._jsonable(dict(content), "memory content"),
                self.limits.memory_bytes,
                "memory content",
                MEMORY_ADVICE,
            )
            revised, ops = self.memory.stage_revision(
                old_id,
                self._jsonable(dict(content), "memory content"),
                now=now,
                confidence=confidence,
                evidence=EvidenceGrade(evidence) if evidence else None,
                reason=reason,
            )
            event = CognitiveEvent(
                EventType.MEMORY_REVISE,
                {"old": old_id, "new": revised.memory_id, "revision": revised.revision, "reason": reason[:200]},
                actor=actor,
                timestamp=now,
            )

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                return StateDelta(
                    summary=f"memory {old_id} revised",
                    evidence={"reason": reason[:200], "revision": revised.revision},
                    writes=ops,
                )

            self.engine.apply(event, mutate, actor=actor, authorization=level, grant=grant)
            return revised

    def recall(
        self,
        query: str = "",
        *,
        kind: Optional[str] = None,
        limit: int = 5,
        attend: bool = False,
        now: Optional[float] = None,
    ) -> List[MemoryItem]:
        """Read memories. ``attend=True`` also makes them the recalled context (``RECALL``)."""
        self._require_open()
        now = self._now(now)
        if attend:
            self._ensure_ready()
        with self._lock:
            items = self.memory.recall(
                query,
                kind=MemoryKind(kind) if kind else None,
                limit=limit,
                now=now,
                weights=strategy_params(self.state)["recall"],
            )
            if attend:
                event = CognitiveEvent(EventType.RECALL, {"query": str(query)[:120]}, actor="kernel", timestamp=now)

                def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                    working.memory_context = [self._memory_ref(item) for item in items][
                        : self.safety.policy.working_memory_capacity
                    ]
                    return StateDelta(
                        summary=f"recalled {len(items)} memor(y/ies)",
                        evidence={"memory_ids": [item.memory_id for item in items]},
                    )

                self.engine.apply(event, mutate, actor="kernel")
            return items

    # ------------------------------------------------------------------ evolution
    def evolve(
        self,
        ops: Optional[List[Dict[str, Any]]] = None,
        *,
        level: Optional[int] = None,
        candidate: Optional[Candidate] = None,
        rationale: str = "",
        trials: Optional[int] = None,
        grant: str = "",
        actor: str = "owner",
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Evaluate a self-modification in a sandbox and commit it only on evidence (``EVOLUTION``).

        ``ops`` is a list of ``{"set": path, "value": v}`` / ``{"delete": path}``
        operations on ``meta_state``. Level 1 tunes parameters, level 2 adds
        skills, level 3 adjusts the metacognitive strategy, level 4 is never
        committed automatically.
        """
        self._ensure_ready()
        now = self._now(now)
        if candidate is None:
            if not ops:
                raise ConfigError("evolve() needs operations or a candidate")
            candidate = SafeRSI.propose(
                int(level if level is not None else level_of(ops)), list(ops), rationale=rationale, now=now
            )
        with self._lock:
            if not self.rsi.usable:
                return {
                    "candidate_id": candidate.candidate_id,
                    "status": "held",
                    "committed": False,
                    "level": candidate.level,
                    "reason": "no evaluator is configured: nothing is committed without evidence",
                }
            names = [capability.name for capability in self.capabilities()]
            result = self.rsi.evaluate(
                candidate, copy.deepcopy(self.state.meta_state), trials=trials, capabilities=names, now=now
            )
            if result.status != "committed":
                return {**result.to_dict(), "committed": False}
            event = CognitiveEvent(
                EventType.EVOLUTION,
                {
                    "candidate_id": candidate.candidate_id,
                    "level": candidate.level,
                    "ops": len(candidate.ops),
                    "metric": result.metric,
                    "baseline": result.baseline,
                    "witness": result.witness,
                },
                actor=actor,
                timestamp=now,
            )

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                working.meta_state = apply_mutation(working.meta_state, list(candidate.ops))
                evolution = working.meta_state.setdefault("evolution", {})
                evolution["committed"] = int(evolution.get("committed", 0)) + 1
                evolution["last"] = {
                    "candidate_id": candidate.candidate_id,
                    "level": candidate.level,
                    "at": float(now),
                    "metric": result.metric,
                    "baseline": result.baseline,
                    "witness": result.witness,
                    "metrics": _bounded(list(result.metrics)),
                }
                _, op = self.life.stage(
                    title=f"self-modification committed (L{candidate.level})",
                    description=(candidate.rationale or result.reason)[:300],
                    kind="evolution",
                    now=now,
                    event_id=new_id("life", 12),
                    importance=0.8,
                    identity_link=1.0,
                    evidence={
                        "candidate_id": candidate.candidate_id,
                        "metric": result.metric,
                        "baseline": result.baseline,
                        "witness": result.witness,
                    },
                )
                return StateDelta(
                    summary=f"evolution L{candidate.level} committed: {result.reason}",
                    evidence={"witness": result.witness, "metric": result.metric, "baseline": result.baseline},
                    confidence=1.0,
                    writes=[op],
                )

            record = self.engine.apply(event, mutate, actor=actor, authorization="owner", grant=grant)
            return {**result.to_dict(), "committed": True, "seq": record.seq}

    # ------------------------------------------------------------------ lifecycle
    def wake(self, reason: str = "", *, now: Optional[float] = None) -> EventRecord:
        self._ensure_ready()
        with self._lock:
            if self.state.lifecycle == "terminated":
                raise KernelError("a terminated kernel cannot be woken")
            if self.state.lifecycle in RUNNING_STATES:
                raise KernelError(f"the kernel is already {self.state.lifecycle}")
            return self.lifecycle.wake(reason or "woken by the host", now=self._now(now))

    def sleep(self, reason: str = "", *, now: Optional[float] = None) -> EventRecord:
        self._ensure_ready()
        with self._lock:
            return self.lifecycle.suspend(reason or "suspended by the host", now=self._now(now))

    def hibernate(self, reason: str = "", *, now: Optional[float] = None) -> EventRecord:
        self._ensure_ready()
        with self._lock:
            return self.lifecycle.hibernate(reason or "hibernated by the host", now=self._now(now))

    def terminate(
        self, reason: str = "shutdown", *, grant: str, actor: str = "owner", now: Optional[float] = None
    ) -> EventRecord:
        """Terminate for good. Owner-only and irreversible: the kernel refuses every further transition."""
        self._ensure_ready()
        with self._lock:
            self.engine.resolve_authorization(actor, "owner", grant)
            return self.lifecycle.terminate(reason, actor=actor, authorization="owner", grant=grant, now=self._now(now))

    # ----------------------------------------------------------------- continuity
    def checkpoint(self, label: str = "latest", *, now: Optional[float] = None) -> Dict[str, Any]:
        """Write a checkpoint. ``latest`` is silent; a named label is also a ``CHECKPOINT`` event."""
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            self._check_label(label)
            if label not in ("latest", None, ""):
                event = CognitiveEvent(EventType.CHECKPOINT, {"label": label}, actor="user", timestamp=now)

                def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                    marks = working.meta_state.setdefault("checkpoints", [])
                    marks.append({"label": label, "seq": self.store.last_seq + 1, "at": float(now)})
                    del marks[:-CHECKPOINT_LOG]
                    return StateDelta(summary=f"checkpoint {label!r}", evidence={"label": label})

                self.engine.apply(event, mutate, actor="user")
            return self._write_checkpoint(label, now)

    @staticmethod
    def _check_label(label: str) -> None:
        if label not in ("latest", None, ""):
            CheckpointStore.check_label(label)

    def _write_checkpoint(self, label: Optional[str], now: float) -> Dict[str, Any]:
        """Serialize the state and its ledgers next to the log. The log stays the only source of truth."""
        try:
            saved = self.continuity.save(self.state, label=None if label in ("latest", None, "") else label, now=now)
        except Exception as exc:
            self._checkpoint_error = f"{type(exc).__name__}: {exc}"
            raise
        self._checkpoint_error = ""
        saved["label"] = label or "latest"
        saved["persisted"] = saved.get("path") is not None
        return saved

    def _checkpoint_after_actions(self, now: float) -> None:
        """Checkpoint once ``policy.checkpoint_every`` actions have run.

        The event is what restarts the counter, so the cadence is in the log and
        survives a restart. A checkpoint that cannot be written is reported
        through :meth:`status`; it never fails the tick, because the log is
        complete with or without it.
        """
        event = CognitiveEvent(
            EventType.CHECKPOINT, {"label": "latest", "automatic": True}, actor="kernel", timestamp=now
        )

        def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
            working.meta_state["actions_since_checkpoint"] = 0
            return StateDelta(
                summary="checkpoint (automatic)",
                evidence={
                    "after_actions": int(self.safety.policy.checkpoint_every),
                    "next_seq": self.store.last_seq + 1,
                },
            )

        self.engine.apply(event, mutate, actor="kernel")
        try:
            self._write_checkpoint("latest", now)
        except Exception:  # reported through status(); the log is complete with or without the file
            _LOG.warning("checkpoint file could not be written", exc_info=True)

    def restore(
        self,
        label: str = "latest",
        *,
        grant: str = "",
        reason: str = "",
        actor: str = "owner",
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Return to a checkpoint. Nothing to do when the kernel already stands there; else owner-only."""
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            payload = self.checkpoints.load(label)
            if payload is None:
                if not self.state_dir:
                    raise ContinuityError("checkpoints need a state directory")
                raise ContinuityError(
                    f"no checkpoint labelled {label!r}"
                    + (f" ({self.checkpoints.last_error})" if self.checkpoints.last_error else "")
                )
            seq = int(payload.get("sequence", -1))
            if self._stands_at(seq):
                return {
                    "label": label,
                    "seq": seq,
                    "restored": False,
                    "changed": False,
                    "reason": "the kernel already stands at this checkpoint",
                }
            return {
                "label": label,
                "restored": True,
                **self.rollback_to(
                    seq, grant=grant, reason=reason or f"restore checkpoint {label!r}", actor=actor, now=now
                ),
            }

    #: Name kept from the first version of the package.
    load = restore

    def _stands_at(self, seq: int) -> bool:
        """Is the log at ``seq``, or just past it with nothing but the rollback that returned there?

        A rollback appends its own record, then wakes the kernel and records
        what its bodies can do. Those few records only say "we returned to
        ``seq``"; anything after them means the kernel moved on.
        """
        last_seq = self.store.last_seq
        if seq == last_seq:
            return True
        tail = self.store.read(after_seq=seq, limit=4)
        if not tail or len(tail) > 3 or len(tail) != last_seq - seq:
            return False
        first = tail[0].event
        payload = first.payload or {}
        if first.type is not EventType.RECOVERY or payload.get("seq") != seq or "removed" not in payload:
            return False
        return all(record.event.type in (EventType.LIFECYCLE, EventType.EMBODIMENT_CHANGE) for record in tail[1:])

    def rollback_to(
        self, seq: int, *, grant: str = "", reason: str = "", actor: str = "owner", now: Optional[float] = None
    ) -> Dict[str, Any]:
        """Truncate the log to ``seq`` and rebuild from what remains. Owner-only; removed records are archived."""
        self._ensure_ready()
        now = self._now(now)
        with self._lock:
            self.engine.resolve_authorization(actor, "owner", grant)  # refused before anything is touched
            target = int(seq)
            last = self.store.last_seq
            if target < 1:
                raise ContinuityError("cannot roll back past genesis (seq 1)")
            if target > last:
                raise ContinuityError(f"cannot roll back to seq {target}: the log ends at {last}")
            if target == last:
                return {"seq": target, "removed": 0, "changed": False, "reason": "the log already ends here"}
            doomed = self.store.read(after_seq=target)
            archive = self.continuity.archive(doomed, now=now, reason=reason or "rollback")
            removed = self.store.truncate_after(target)
            state, replayed, info = self.continuity.replay(use_checkpoint=False)
            self.engine.state.__dict__.update(state.__dict__)
            last_record = self.store.last()
            self.engine.state.last_event_id = last_record.event.event_id if last_record else ""
            self._adopt_state()
            event = CognitiveEvent(
                EventType.RECOVERY,
                {"seq": target, "removed": len(removed), "reason": reason[:200]},
                actor=actor,
                timestamp=now,
            )

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                working.continuity_epoch = int(working.continuity_epoch) + 1
                if "recovering" in LIFECYCLE_TRANSITIONS.get(working.lifecycle, set()):
                    working.lifecycle = "recovering"
                working.meta_state["inflight"] = None
                working.meta_state["rollback"] = {
                    "seq": target,
                    "removed": len(removed),
                    "at": float(now),
                    "reason": reason[:200],
                    "archive": archive.get("location"),
                }
                working.attention_target = "idle"
                _, op = self.life.stage(
                    title="rolled back",
                    description=f"log truncated to seq {target}; {len(removed)} record(s) archived. {reason}"[:400],
                    kind="recovery",
                    now=now,
                    event_id=new_id("life", 12),
                    importance=0.9,
                    identity_link=0.0,
                    evidence={"seq": target, "removed": len(removed), "archive": archive.get("location")},
                )
                return StateDelta(
                    summary=f"rolled back to seq {target}",
                    evidence={"seq": target, "removed": len(removed), "replayed": replayed},
                    writes=[op],
                )

            record = self.engine.apply(event, mutate, actor=actor, authorization="owner", grant=grant)
            if self.lifecycle.can("awake"):
                self.lifecycle.wake("rollback complete", now=now)
            if not self.lifecycle.is_terminal:
                # The bodies are live objects: say plainly what they can do at the point we returned to.
                # (A kernel that stays terminated -- its termination was not rolled away -- records nothing.)
                self._resync_embodiment(now, reason="rollback")
            refreshed = self.checkpoint("latest", now=now)
            return {
                "seq": target,
                "removed": len(removed),
                "changed": True,
                "archive": archive,
                "replayed": replayed,
                "boot": info,
                "epoch": self.state.continuity_epoch,
                "recovery_seq": record.seq,
                "checkpoint": refreshed,
            }

    def state_at(self, seq: int) -> CognitiveState:
        """Rebuild the hot state as it was after ``seq`` (read-only)."""
        self._require_open()
        with self._lock:
            target = max(0, min(int(seq), self.store.last_seq))
            document = canonical_base()
            for record in self.store.read(0, target):
                document = apply_ops(document, record.ops)
            return CognitiveState.from_snapshot(document)

    def log(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Summaries of the last ``limit`` events (audit view; never state)."""
        self._require_open()
        with self._lock:
            out: List[Dict[str, Any]] = []
            for record in self.store.read(after_seq=max(self.store.last_seq - max(int(limit), 0), 0)):
                out.append(
                    {
                        "seq": record.seq,
                        "type": record.event.type.value,
                        "actor": record.event.actor,
                        "at": utc_iso(record.event.timestamp) if record.event.timestamp else "",
                        "summary": record.state_delta.get("summary", ""),
                        "ops": len(record.ops),
                        "writes": len(record.writes),
                        "evidence": _bounded(dict(record.evidence)),
                    }
                )
            return out

    # --------------------------------------------------------------------- model
    def switch_model(
        self, model: ModelAdapter, *, grant: str, reason: str = "", actor: str = "owner", now: Optional[float] = None
    ) -> EventRecord:
        """Swap the language model (``MODEL_SWITCH``). Identity, memory and goals do not move."""
        self._ensure_ready()
        now = self._now(now)
        description = self._jsonable(model.describe(), "model description")
        with self._lock:
            fingerprint = self.identity.fingerprint()
            previous = self._model_description()
            event = CognitiveEvent(
                EventType.MODEL_SWITCH,
                {"from": previous.get("name"), "to": description.get("name"), "reason": reason[:200]},
                actor=actor,
                timestamp=now,
            )

            def mutate(working: CognitiveState, context: TransitionContext) -> StateDelta:
                working.embodiment["model"] = description
                working.embodiment["updated_at"] = float(now)
                _, op = self.life.stage(
                    title="model switched",
                    description=f"{previous.get('name')} -> {description.get('name')}: {reason}"[:400],
                    kind="model",
                    now=now,
                    event_id=new_id("life", 12),
                    importance=0.7,
                    identity_link=0.0,
                    evidence={
                        "from": previous.get("name"),
                        "to": description.get("name"),
                        "identity_fingerprint": fingerprint,
                    },
                )
                return StateDelta(
                    summary=f"model {previous.get('name')} -> {description.get('name')}",
                    evidence={"identity_fingerprint": fingerprint},
                    writes=[op],
                )

            record = self.engine.apply(event, mutate, actor=actor, authorization="owner", grant=grant)
            self.llm = model
            if isinstance(self.planner, KernelPlanner) and (
                self.planner.llm_planner is None or isinstance(self.planner.llm_planner, PromptPlanner)
            ):
                self.planner.llm_planner = self._model_planner(model)
            if self.identity.fingerprint() != fingerprint:
                raise ContinuityError("identity changed during a model switch")
            return record

    # ------------------------------------------------------------------ reporting
    def status(self) -> Dict[str, Any]:
        """Read-only status for dashboards and tests."""
        self._require_open()
        with self._lock:
            state = self.state
            probe = self._probe()
            goal = state.goal() or {}
            strategy = dict(state.meta_state.get("strategy") or {})
            policy_checkpoint_every = self.safety.policy.checkpoint_every
            calibration = self.self_model.calibration(probe)
            try:
                health: Any = self.embodiment.health()
            except Exception as exc:  # a broken body must not break the status call
                health = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            return {
                "agent_id": state.agent_id,
                "name": str(state.identity.get("name", state.name)),
                "kernel_version": KERNEL_VERSION,
                "lifecycle": state.lifecycle,
                "continuity_epoch": int(state.continuity_epoch),
                "state_version": int(state.state_version),
                "state_hash": state.state_hash()[:16],
                "events": self.store.count(),
                "last_seq": self.store.last_seq,
                "backend": self.store.backend_name,
                "state_dir": self.state_dir,
                "identity_fingerprint": self.identity.fingerprint()[:16],
                "active_goal": {
                    key: goal.get(key)
                    for key in (
                        "goal_id",
                        "description",
                        "source",
                        "layer",
                        "progress",
                        "status",
                        "plan_cursor",
                        "plan_count",
                        "attempts",
                        "failures",
                    )
                }
                if goal
                else None,
                "open_goals": len(self.goals.open_goals(state)),
                "needs": self.psi.snapshot(state),
                "vector": state.vector.to_dict(),
                "governance": {
                    "mode": state.governance.get("mode", "normal"),
                    "safety_budget": state.vector.safety_budget,
                    "pending_confirmations": len(state.governance.get("pending") or {}),
                    "blocked_total": int((state.governance.get("counts") or {}).get("blocked", 0)),
                    "autonomy_level": self.safety.policy.autonomy_level,
                },
                "strategy": {
                    key: strategy.get(key) for key in ("verification_level", "confirmation_bias", "risk_appetite")
                },
                "self_model": {
                    "skills": len(self.self_model.skills(probe)),
                    "blindspots": len(self.self_model.blindspots(probe)),
                    "brier": calibration["brier"],
                    "verification": dict(probe.self_model.get("verification") or {}),
                },
                "ledgers": self.projections.counts(),
                "world_confidence": state.vector.world_confidence,
                "inflight": bool(state.meta_state.get("inflight")),
                "ready": self._ready,
                "checkpoint": {
                    "due_in": max(
                        int(policy_checkpoint_every) - int(state.meta_state.get("actions_since_checkpoint", 0)), 0
                    ),
                    "error": self._checkpoint_error,
                },
                "escalations": len(state.meta_state.get("escalations") or []),
                "model": self._model_description(),
                "embodiment": {
                    "name": self.embodiment.name,
                    "capabilities": len(self.capabilities()),
                    "health": health,
                },
                "closed": self._closed,
            }

    def describe(self) -> str:
        """The status as text, for logs and terminals."""
        self._require_open()
        data = self.status()
        goal = data["active_goal"]
        lines = [
            f"{data['name']} ({data['agent_id']}) · {data['lifecycle']} · epoch {data['continuity_epoch']} · "
            f"{data['events']} event(s) · hash {data['state_hash']}",
            f"identity {data['identity_fingerprint']} · model {data['model'].get('name')} · "
            f"body {data['embodiment']['name']} ({data['embodiment']['capabilities']} capabilities)",
            "goal: " + (f"{goal['description'][:60]!r} {goal['progress']:.0%} [{goal['status']}]" if goal else "none"),
            f"strategy: verification L{data['strategy']['verification_level']} · bias {data['strategy']['confirmation_bias']} · appetite {data['strategy']['risk_appetite']}",
            f"governance: {data['governance']['mode']} · budget {data['governance']['safety_budget']:.3f} · "
            f"{data['governance']['pending_confirmations']} pending confirmation(s)",
            "needs: " + ", ".join(f"{key} {value:.2f}" for key, value in data["needs"].items()),
            "ledgers: "
            + ", ".join(f"{key} {value}" for key, value in data["ledgers"].items())
            + (  # the Brier score is undefined until the kernel has predicted something
                f" · self-model brier {data['self_model']['brier']:.3f}"
                if data["self_model"]["brier"] is not None
                else " · self-model brier n/a (no predictions yet)"
            ),
        ]
        return "\n".join(lines)

    def snapshot(self, life_events: int = 50) -> Dict[str, Any]:
        """Everything a runtime wants to persist or show next to the log (the log stays authoritative)."""
        self._require_open()
        with self._lock:
            state = self.state
            return {
                "status": self.status(),
                "identity": copy.deepcopy(state.identity),
                "goals": copy.deepcopy(state.goals),
                "workspace": copy.deepcopy(state.workspace),
                "self_model": self.self_model.snapshot(self._probe()),
                "strategy": copy.deepcopy(state.meta_state.get("strategy") or {}),
                "life": self.life.snapshot()[-max(int(life_events), 0) :],
                "recent_log": self.log(10),
            }

    # --------------------------------------------------------------------- close
    def close(self, *, checkpoint: bool = True) -> None:
        """Checkpoint (best effort) and close the log. The kernel cannot be used afterwards."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if checkpoint and self.state_dir and self.store.backend_name != "memory":
                    # Written directly: closing must never finish a boot (ready()) as a side effect.
                    self.continuity.save(self.state, label=None, now=self.clock.now())
            except Exception:  # the log is complete whatever happened to the checkpoint
                _LOG.warning("checkpoint on close failed; the next open replays the log", exc_info=True)
            finally:
                self.store.close()
                self._release_state_lock()

    def __enter__(self) -> CognitiveKernel:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __repr__(self) -> str:  # pragma: no cover - convenience only
        return f"CognitiveKernel(agent_id={self.agent_id!r}, name={self.name!r}, lifecycle={self.state.lifecycle!r})"
