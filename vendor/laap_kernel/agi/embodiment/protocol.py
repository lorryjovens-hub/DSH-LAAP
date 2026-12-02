"""Governed embodiment: what the kernel can do, and through which body.

An ``Embodiment`` is the only exit from the kernel to the world. It exposes
*capabilities*, each with a declared risk, authorization floor, reversibility,
resource cost, preconditions and effect schema. The kernel never calls a body
directly: an action goes through governance first (``governance``), then the
embodiment executes it and returns an ``Observation``.

Bodies can be local functions, a coding agent (PI SDK), a browser, a robot or a
device fleet. ``CompositeEmbodiment`` routes a capability to the body that
declares it, which is where new bodies attach.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol, runtime_checkable

__all__ = [
    "Action",
    "Body",
    "Capability",
    "CompositeEmbodiment",
    "Embodiment",
    "LocalEmbodiment",
    "Observation",
]


@dataclass
class Capability:
    """A declared, governable unit of action.

    ``risk`` is the inherent risk in [0, 1] (the effective risk of an action is
    ``max(action.risk, capability.risk)``); ``authorization`` is the minimum
    level a caller must hold; ``preconditions`` name boolean conditions the
    kernel checks before execution; ``compensate_with`` names the capability
    that undoes this one.
    """

    name: str
    description: str = ""
    risk: float = 0.1
    reversible: bool = True
    cost: float = 0.1
    latency_s: float = 0.1
    authorization: str = "system"
    preconditions: List[str] = field(default_factory=list)
    effects: Dict[str, Any] = field(default_factory=dict)
    compensate_with: str = ""
    rate_limit_per_minute: int = 0
    kernel_modifying: bool = False
    body: str = "local"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Action:
    """One intended act: a capability plus its arguments and declared risk."""

    capability: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    expected_effects: Dict[str, Any] = field(default_factory=dict)
    risk: float = 0.1
    reversible: bool = True
    authorization: str = "system"
    goal_id: str = ""
    action_id: str = field(default_factory=lambda: f"act_{uuid.uuid4().hex[:12]}")
    confirmation_token: str = ""
    source: str = "kernel"
    step_id: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Observation:
    """What came back from the body."""

    success: bool
    data: Dict[str, Any] = field(default_factory=dict)
    error: str = ""
    timestamp: float = field(default_factory=time.time)
    action_id: str = ""
    transient: bool = False
    body: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@runtime_checkable
class Embodiment(Protocol):
    def capabilities(self) -> List[Capability]:
        """Capabilities this embodiment can currently perform."""

    def execute(self, action: Action) -> Observation:
        """Perform an action. Must not raise: report failures in the observation."""

    def health(self) -> Dict[str, Any]:
        """Operational status of the body (``{"ok": bool, ...}``)."""


@runtime_checkable
class Body(Protocol):
    """A source of capabilities (device, service, agent) that can be bound to a kernel."""

    name: str

    def capabilities(self) -> List[Capability]: ...

    def execute(self, action: Action) -> Observation: ...

    def health(self) -> Dict[str, Any]: ...


class LocalEmbodiment:
    """In-process capabilities: plain callables registered by the host."""

    def __init__(self, name: str = "local") -> None:
        self.name = name
        self.handlers: Dict[str, Callable[[Action], Observation]] = {}
        self._caps: Dict[str, Capability] = {}
        self._lock = threading.RLock()
        self.executed = 0
        self.failed = 0

    def register(self, capability: Capability, handler: Callable[[Action], Observation]) -> Capability:
        if not capability.name:
            raise ValueError("capability needs a name")
        capability.body = self.name  # the body that actually runs it owns it
        with self._lock:
            self._caps[capability.name] = capability
            self.handlers[capability.name] = handler
        return capability

    def unregister(self, name: str) -> bool:
        with self._lock:
            self.handlers.pop(name, None)
            return self._caps.pop(name, None) is not None

    def capabilities(self) -> List[Capability]:
        with self._lock:
            return list(self._caps.values())

    def capability(self, name: str) -> Optional[Capability]:
        with self._lock:
            return self._caps.get(name)

    def execute(self, action: Action) -> Observation:
        with self._lock:
            handler = self.handlers.get(action.capability)
        if handler is None:
            return Observation(
                False,
                error=f"capability_not_found:{action.capability}",
                action_id=action.action_id,
                body=self.name,
            )
        try:
            raw: Any = handler(action)  # typed as Observation; a host may still return a plain value
        except Exception as exc:  # a body failure must surface as data, never as a crash
            self.executed += 1  # the attempt reached the body, so it counts; failure is a subset
            self.failed += 1
            return Observation(
                False,
                error=f"{type(exc).__name__}: {exc}",
                action_id=action.action_id,
                transient=isinstance(exc, (TimeoutError, ConnectionError)),
                body=self.name,
            )
        if isinstance(raw, Observation):
            result = raw
        else:
            result = Observation(bool(raw), {} if raw is True else {"value": raw}, action_id=action.action_id)
        self.executed += 1  # attempts that reached the handler; failed counts the unsuccessful ones
        if not result.success:
            self.failed += 1
        result.action_id = result.action_id or action.action_id
        result.body = self.name
        return result

    def health(self) -> Dict[str, Any]:
        total = self.executed  # attempts that reached the handler; failed is a subset of them
        return {
            "ok": True,
            "body": self.name,
            "capabilities": len(self._caps),
            "executed": self.executed,
            "failed": self.failed,
            "failure_rate": round(self.failed / total, 6) if total else 0.0,
        }


class CompositeEmbodiment:
    """Routes each capability to the body that declares it.

    A capability name is unique across bodies; registering it twice raises so a
    host never gets silent routing surprises. Every body's ``health()`` is
    reported through :meth:`health`; with ``strict_health`` the router also
    asks before each action, so a body that is known to be down fails fast with
    a transient error instead of hanging on a dead connection.
    """

    def __init__(self, *, strict_health: bool = False) -> None:
        self._bodies: Dict[str, Embodiment] = {}
        self._routes: Dict[str, str] = {}
        self._lock = threading.RLock()
        self.strict_health = bool(strict_health)

    def bind(self, body: Embodiment) -> None:
        name = getattr(body, "name", type(body).__name__.lower())
        with self._lock:
            for capability in body.capabilities():
                owner = self._routes.get(capability.name)
                if owner is not None and owner != name:
                    raise ValueError(f"capability {capability.name!r} is already provided by body {owner!r}")
            self._bodies[name] = body
            self.refresh(name)

    def body(self, name: str) -> Optional[Embodiment]:
        with self._lock:
            return self._bodies.get(name)

    def owner(self, capability: str) -> Optional[str]:
        """Name of the body that provides ``capability`` (the router's own knowledge)."""
        with self._lock:
            return self._routes.get(capability)

    def refresh(self, name: Optional[str] = None) -> None:
        """Re-read the capability list of one body (or all bodies)."""
        with self._lock:
            targets = [name] if name else list(self._bodies)
            for target in targets:
                body = self._bodies[target]
                for capability in body.capabilities():
                    self._routes[capability.name] = target

    def unbind(self, name: str) -> bool:
        with self._lock:
            if name not in self._bodies:
                return False
            del self._bodies[name]
            self._routes = {cap: body for cap, body in self._routes.items() if body != name}
            return True

    def bodies(self) -> List[str]:
        with self._lock:
            return list(self._bodies)

    def capabilities(self) -> List[Capability]:
        with self._lock:
            out: List[Capability] = []
            for body in self._bodies.values():
                out.extend(body.capabilities())
            return out

    def execute(self, action: Action) -> Observation:
        with self._lock:
            route = self._routes.get(action.capability)
            body = self._bodies.get(route) if route else None
        if body is None:
            return Observation(
                False,
                error=f"capability_not_found:{action.capability}",
                action_id=action.action_id,
            )
        if self.strict_health and not self._healthy(body):
            return Observation(
                False,
                error=f"body_unhealthy:{route}",
                action_id=action.action_id,
                transient=True,
                body=str(route),
            )
        return body.execute(action)

    def probe(self, action_id: str, body: Optional[str] = None) -> Optional[str]:
        """Ask what became of an action a previous process started.

        ``body`` names the body that ran it when that is known; otherwise every
        body that can answer is asked. Only a definite answer counts
        (``executed``, ``failed`` or ``not_run``); a body that cannot say so,
        or whose probe fails, leaves the outcome unknown.
        """
        with self._lock:
            targets = [self._bodies[body]] if body in self._bodies else list(self._bodies.values())
        for target in targets:
            probe = getattr(target, "probe", None)
            if not callable(probe):
                continue
            try:
                verdict = probe(action_id)
            except Exception:  # a body that cannot say is treated as not knowing
                continue
            if isinstance(verdict, str) and verdict.lower() in ("executed", "failed", "not_run"):
                return verdict.lower()
        return None

    @staticmethod
    def _healthy(body: Embodiment) -> bool:
        try:
            return bool(body.health().get("ok", True))
        except Exception:  # a body whose health check crashes is not healthy
            return False

    def health(self) -> Dict[str, Any]:
        with self._lock:
            bodies = dict(self._bodies)
        report: Dict[str, Any] = {"ok": True, "bodies": {}}
        for name, body in bodies.items():
            try:
                status = body.health()
            except Exception as exc:  # a broken body must not break the status call
                status = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            report["bodies"][name] = status
            report["ok"] = report["ok"] and bool(status.get("ok", False))
        return report


def as_actions(items: Iterable[Any]) -> List[Action]:
    """Coerce dicts or ``Action`` objects into ``Action`` (host convenience)."""
    out: List[Action] = []
    for item in items:
        if isinstance(item, Action):
            out.append(item)
        elif isinstance(item, dict):
            out.append(Action(**item))
        else:
            raise TypeError(f"cannot interpret {item!r} as an action")
    return out
