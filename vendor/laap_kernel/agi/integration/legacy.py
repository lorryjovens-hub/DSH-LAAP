"""Adapters for modules that predate the kernel.

A legacy module (an old world model, a memory system, a PSI driver, a provider)
is *advisory*: it may answer questions and do work for the kernel, and it never
writes the kernel's state. That is the whole point of the kernel -- one state,
one transition gate -- so these adapters are deliberately read-only towards the
outside and thin towards the module.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from laap_kernel.agi.errors import KernelError

__all__ = ["LEGACY_ATTRIBUTES", "LegacyAdapter", "LegacyRegistry", "attach_existing_agent"]

#: Kernel-side name -> attribute of a legacy ``AGIAgent``.
LEGACY_ATTRIBUTES: Dict[str, str] = {
    "world": "world",
    "self_model": "self_model",
    "causal": "causal",
    "analogical": "analogical",
    "memory_system": "memory_system",
    "memory": "unified_memory",
    "autonomy": "autonomy",
    "conscious": "conscious",
    "psi": "psi_driver",
    "meta": "meta_monitor",
    "safety": "security",
    "rsi": "evolution",
    "cognitive_bus": "cognitive_bus",
    "workspace": "consciousness_harness",
    "llm": "hermes",
    "whale_mind": "whale_mind",
    "deepseek": "deepseek_provider",
}

_SNAPSHOT_METHODS = ("get_state", "snapshot", "stats", "state")


def _plain(value: Any) -> Dict[str, Any]:
    """A module's answer as a dict, whatever shape it came in."""
    if isinstance(value, dict):
        return dict(value)
    if hasattr(value, "to_dict") and callable(value.to_dict):
        out = value.to_dict()
        return dict(out) if isinstance(out, dict) else {"value": out}
    if hasattr(value, "__dict__"):
        return dict(vars(value))
    return {"value": value}


class LegacyAdapter:
    """One legacy module behind a name, with a read-only view of what it reports."""

    def __init__(self, name: str, module: Any, capabilities: Optional[Iterable[str]] = None) -> None:
        self.name = str(name).strip()
        if not self.name:
            raise KernelError("a legacy module needs a name")
        self.module = module
        self.capabilities: List[str] = sorted({str(item) for item in (capabilities or [])})

    def __repr__(self) -> str:  # pragma: no cover - convenience only
        return f"LegacyAdapter({self.name!r}, {type(self.module).__name__})"

    def snapshot(self) -> Dict[str, Any]:
        """What the module reports about itself: the first of its state methods that answers.

        A module that fails to answer is reported as unavailable, with the
        reason, instead of looking like an empty module.
        """
        for method in _SNAPSHOT_METHODS:
            function = getattr(self.module, method, None)
            if not callable(function):
                continue
            try:
                return _plain(function())
            except Exception as exc:  # a legacy module must never break the kernel's status call
                return {"unavailable": f"{type(exc).__name__}: {exc}"}
        return {}

    def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """Call one of the module's methods. The kernel decides when; the module never decides for it."""
        function = getattr(self.module, method, None)
        if not callable(function):
            raise KernelError(f"legacy module {self.name!r} has no method {method!r}")
        return function(*args, **kwargs)


class LegacyRegistry:
    """The legacy modules this kernel is connected to, by name."""

    def __init__(self) -> None:
        self._adapters: Dict[str, LegacyAdapter] = {}

    def register(self, name: str, module: Any, capabilities: Optional[Iterable[str]] = None) -> LegacyAdapter:
        """Attach a module. Registering a name again replaces the module behind it."""
        adapter = LegacyAdapter(name, module, capabilities)
        self._adapters[adapter.name] = adapter
        return adapter

    def detach(self, name: str) -> bool:
        return self._adapters.pop(str(name).strip(), None) is not None

    def names(self) -> List[str]:
        return sorted(self._adapters)

    def get(self, name: str) -> Optional[LegacyAdapter]:
        return self._adapters.get(str(name).strip())

    def __contains__(self, name: object) -> bool:
        return name in self._adapters

    def __len__(self) -> int:
        return len(self._adapters)

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        return {name: self._adapters[name].snapshot() for name in sorted(self._adapters)}


def attach_existing_agent(registry: LegacyRegistry, agent: Any, *, replace: bool = True) -> List[str]:
    """Attach every legacy module an existing ``AGIAgent`` holds. Returns the names that were attached."""
    attached: List[str] = []
    for name, attribute in LEGACY_ATTRIBUTES.items():
        module = getattr(agent, attribute, None)
        if module is None or (not replace and name in registry):
            continue
        registry.register(name, module)
        attached.append(name)
    return attached
