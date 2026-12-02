"""The runtime facade: what a host application talks to.

One runtime is one agent: one :class:`CognitiveKernel`, one log, one body
graph. The kernel leaves three decisions to its host, and the runtime is where
they are made:

* **Where the agent lives.** A kernel is durable unless the host says
  otherwise. The log and checkpoints go to ``state_dir`` when given, else to
  ``$LAAP_STATE_DIR``, else to ``./.laap_state/<agent_id>``. A runtime opened
  again on the same directory is the same agent, continued. ``persist=False``
  keeps the kernel in memory (tests, sandboxes).
* **Who the agent is.** ``agent_id`` defaults to a slug of ``name``. It used to
  be random, which with a durable log meant a second run could never continue
  the first; a name is what a person reuses, so that is what the id follows.
* **What it is connected to.** Bodies, capabilities and legacy modules are
  attached here, and every attachment is an event in the log.

The facade adds no state of its own: everything it returns comes from the
kernel, and anything that changes the agent goes through the kernel's
transition gate.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from laap_kernel.agi.embodiment.protocol import Capability, CompositeEmbodiment, Embodiment
from laap_kernel.agi.errors import ConfigError
from laap_kernel.agi.governance.permissions import KernelPolicy
from laap_kernel.agi.integration.legacy import LegacyRegistry, attach_existing_agent
from laap_kernel.agi.kernel import CognitiveKernel
from laap_kernel.agi.kernel.clock import Clock
from laap_kernel.agi.kernel.state import CognitiveState
from laap_kernel.agi.model import ModelAdapter
from laap_kernel.agi.world.adapter import WorldAdapter

__all__ = ["LAAPRuntime", "Perception", "default_state_dir"]

#: What ``process`` accepts: a text, or a perception the kernel takes as it is.
Perception = Union[str, Dict[str, Any]]

STATE_DIR_ENV = "LAAP_STATE_DIR"
OWNER_GRANT_ENV = "LAAP_OWNER_GRANT"


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return slug or "agent"


def default_state_dir(agent_id: str, *, base: Optional[str] = None) -> str:
    """Where a durable runtime keeps its agent when the host does not say.

    ``base`` (normally ``$LAAP_STATE_DIR``) is used as it is. Without one the
    agent gets a directory of its own under ``./.laap_state``, so two agents
    started from the same place never share a log.
    """
    if base:
        return base
    return str(Path.cwd() / ".laap_state" / _slug(agent_id))


class LAAPRuntime:
    """Host-facing facade over one cognitive kernel."""

    def __init__(
        self,
        name: str = "Aris",
        agent_id: Optional[str] = None,
        state_dir: Optional[str] = None,
        legacy_agent: Any = None,
        llm: Optional[ModelAdapter] = None,
        world: Optional[Any] = None,
        embodiment: Optional[Embodiment] = None,
        *,
        owner_grant: Optional[str] = None,
        policy: Optional[KernelPolicy] = None,
        backend: str = "sqlite",
        clock: Optional[Clock] = None,
        resume: bool = True,
        persist: bool = True,
        **kernel_options: Any,
    ) -> None:
        """
        :param name: the agent's display name.
        :param agent_id: stable identity; defaults to ``laap_<slug of name>``.
        :param state_dir: where the log and checkpoints live. ``None`` means
            ``$LAAP_STATE_DIR`` or ``./.laap_state/<agent_id>``.
        :param legacy_agent: an existing ``AGIAgent`` whose modules should advise
            this kernel (see :mod:`laap_kernel.agi.integration.legacy`).
        :param llm: the language model organ (a :class:`ModelAdapter`).
        :param world: a :class:`WorldAdapter`, or a legacy world module, which is
            wrapped in one.
        :param embodiment: the body. Capabilities registered later go to the
            in-process local body.
        :param owner_grant: secret that authorizes owner-level transitions
            (termination, rollback, model switch). Defaults to
            ``$LAAP_OWNER_GRANT``. Without one, those transitions are impossible.
        :param backend: ``sqlite`` (default), ``jsonl`` or ``memory``.
        :param resume: continue the log in ``state_dir``. ``False`` with an
            existing log is refused: history is never truncated implicitly.
        :param persist: ``False`` keeps the kernel in memory; ``state_dir`` must
            then not be given.
        :param kernel_options: any other :class:`CognitiveKernel` argument
            (``policy``, ``planner``, ``limits``, ``rsi``, ...).
        """
        self.name = str(name)
        self.agent_id = str(agent_id).strip() if agent_id else f"laap_{_slug(name)}"
        if not self.agent_id:
            raise ConfigError("agent_id must be a non-empty string")
        self._owner_grant: Optional[str] = (
            owner_grant if owner_grant is not None else (os.environ.get(OWNER_GRANT_ENV) or None)
        )

        if not persist:
            if state_dir:
                raise ConfigError("persist=False keeps the kernel in memory; do not pass state_dir")
            self.state_dir: Optional[str] = None
            backend = "memory"
        else:
            self.state_dir = str(state_dir or default_state_dir(self.agent_id, base=os.environ.get(STATE_DIR_ENV)))
        if world is not None and not isinstance(world, WorldAdapter):
            world = WorldAdapter(world)  # a legacy world module: behind the adapter, never a second state
        self.kernel = CognitiveKernel(
            self.agent_id,
            self.name,
            self.state_dir,
            world=world,
            llm=llm,
            embodiment=embodiment,
            policy=policy,
            owner_grant=self._owner_grant,
            backend=backend,
            clock=clock,
            resume=resume,
            **kernel_options,
        )
        self.legacy = LegacyRegistry()
        if legacy_agent is not None:
            self.attach_legacy(legacy_agent)

    # -- what the agent is connected to ---------------------------------------
    @property
    def state(self) -> CognitiveState:
        """The kernel's canonical state (read it; change it only through the kernel)."""
        return self.kernel.state

    @property
    def embodiment(self) -> Embodiment:
        """The kernel's body router: the same object for the life of the runtime."""
        return self.kernel.embodiment

    def attach_legacy(self, legacy_agent: Any, *, replace: bool = True, now: Optional[float] = None) -> List[str]:
        """Attach an existing ``AGIAgent``'s modules and record their names in the log."""
        names = attach_existing_agent(self.legacy, legacy_agent, replace=replace)
        self.kernel.attach_legacy(self.legacy.names(), now=now)
        return names

    def attach_module(
        self, name: str, module: Any, capabilities: Optional[List[str]] = None, *, now: Optional[float] = None
    ) -> str:
        """Attach one legacy module by name."""
        self.legacy.register(name, module, capabilities)
        self.kernel.attach_legacy(self.legacy.names(), now=now)
        return name

    def detach_module(self, name: str, *, now: Optional[float] = None) -> bool:
        """Detach a legacy module. ``False`` when no module of that name was attached."""
        if not self.legacy.detach(name):
            return False
        self.kernel.attach_legacy(self.legacy.names(), now=now)
        return True

    def capability(self, capability: Any, handler: Any = None) -> Capability:
        """Declare a capability the kernel may use (see ``CognitiveKernel.register_capability``)."""
        return self.kernel.register_capability(capability, handler)

    def bind(self, body: Embodiment) -> CompositeEmbodiment:
        """Bind a body (a device, a service, a coding agent)."""
        return self.kernel.bind_body(body)

    # -- the loop ---------------------------------------------------------------
    def process(
        self,
        text: Perception,
        source: str = "user",
        *,
        now: Optional[float] = None,
        max_steps: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Perceive something, then think and act until the kernel needs the outside again.

        Returns the run report (``steps``, ``actions``, ``succeeded``,
        ``failed``, ``completed``, ``status``, ``results``) with a ``perception``
        section saying what became of the input -- including whether it was too
        large and was shortened.
        """
        content: Dict[str, Any] = {"text": text} if isinstance(text, str) else dict(text)
        perceived = self.kernel.ingest(content, source, now=now)
        report = self.kernel.run(max_steps, now=now)
        return {
            **report,
            "perception": {
                "item_id": perceived["item_id"],
                "attended": perceived["attended"],
                "bytes": perceived["bytes"],
                "truncated": perceived["truncated"],
                "seq": perceived["seq"],
            },
        }

    def step(
        self, perception: Optional[Perception] = None, *, source: str = "external", now: Optional[float] = None
    ) -> Dict[str, Any]:
        """Run one tick: at most one action, every decision on the log."""
        return self.kernel.step(perception, source=source, now=now).to_dict()

    def run(self, max_steps: Optional[int] = None, *, now: Optional[float] = None) -> Dict[str, Any]:
        """Think and act without new input."""
        return self.kernel.run(max_steps, now=now)

    def act(
        self,
        action: Any,
        *,
        authorization: Optional[str] = None,
        grant: str = "",
        initiator: str = "user",
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Run exactly one action through governance, outside the loop."""
        return self.kernel.act(action, authorization=authorization, grant=grant, initiator=initiator, now=now).to_dict()

    # -- continuity ---------------------------------------------------------------
    def save(self, label: str = "latest", *, now: Optional[float] = None) -> Dict[str, Any]:
        """Write a checkpoint. ``latest`` is silent; a named label is also an event."""
        return self.kernel.checkpoint(label, now=now)

    def load(
        self, label: str = "latest", *, grant: Optional[str] = None, reason: str = "", now: Optional[float] = None
    ) -> Dict[str, Any]:
        """Return to a checkpoint. Nothing to do when the kernel already stands there.

        Rolling back is the owner's call: ``grant`` defaults to the owner grant
        this runtime was configured with, and without one a rollback is refused.
        """
        return self.kernel.restore(
            label,
            grant=(self._owner_grant or "") if grant is None else grant,
            reason=reason,
            now=now,
        )

    # -- reporting ------------------------------------------------------------------
    def status(self) -> Dict[str, Any]:
        """Read-only status for dashboards and logs. Never contains the owner grant."""
        return self.kernel.status()

    def snapshot(self, life_events: int = 50) -> Dict[str, Any]:
        """Status, identity, goals, workspace, strategy and recent life events, as plain data."""
        return self.kernel.snapshot(life_events)

    def describe(self) -> str:
        """The status as text, for terminals and log files."""
        return self.kernel.describe()

    # -- lifetime -------------------------------------------------------------------
    def ready(self, *, now: Optional[float] = None) -> Dict[str, Any]:
        """Finish booting after a restart (settle an interrupted action, record the bodies)."""
        return self.kernel.ready(now=now)

    def close(self, *, checkpoint: bool = True) -> None:
        """Checkpoint (best effort) and close the log. The runtime cannot be used afterwards."""
        self.kernel.close(checkpoint=checkpoint)

    def __enter__(self) -> LAAPRuntime:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __repr__(self) -> str:  # pragma: no cover - convenience only
        return f"LAAPRuntime(name={self.name!r}, agent_id={self.agent_id!r}, state_dir={self.state_dir!r})"
