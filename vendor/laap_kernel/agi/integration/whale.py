"""Bridge to the repository's WhaleMind.

WhaleMind is a model-facing consciousness and identity adapter: it *reports*
how things look from its side. The kernel stays the only owner of identity,
memory and goals, so this bridge reads from WhaleMind and writes nothing to it.
What WhaleMind reports may enter the kernel in one form only -- as a memory
that says who reported it.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from laap_kernel.agi.errors import IdentityConflictError

__all__ = ["WhaleMindAdapter"]


class WhaleMindAdapter:
    """Read what a WhaleMind says about itself; offer it to the kernel as a report, never as state."""

    def __init__(self, whale_mind: Any) -> None:
        self.whale_mind = whale_mind

    def _ask(self, method: str) -> Dict[str, Any]:
        function = getattr(self.whale_mind, method, None)
        if not callable(function):
            return {}
        try:
            answer = function()
        except Exception as exc:  # a failing adapter is reported as absent, never raised into the kernel
            return {"unavailable": f"{type(exc).__name__}: {exc}"}
        if hasattr(answer, "__dict__") and not isinstance(answer, dict):
            return dict(vars(answer))
        return dict(answer) if isinstance(answer, dict) else {"value": answer}

    def snapshot(self) -> Dict[str, Any]:
        """WhaleMind's own view of its continuity and identity (``introspect()``)."""
        return self._ask("introspect")

    def inner_state(self) -> Dict[str, Any]:
        """WhaleMind's current inner state (needs, mood and the like)."""
        return self._ask("inner_state")

    def report(self) -> Dict[str, Any]:
        return {
            "available": bool(self.snapshot() or self.inner_state()),
            "snapshot": self.snapshot(),
            "inner_state": self.inner_state(),
        }

    def reported_name(self) -> Optional[str]:
        """The name WhaleMind goes by, if it says; ``None`` when it does not."""
        snapshot = self.snapshot()
        identity = snapshot.get("identity")
        name = identity.get("name") if isinstance(identity, dict) else snapshot.get("name")
        return str(name) if isinstance(name, str) and name.strip() else None

    def sync_to_kernel(self, kernel: Any, *, strict: bool = False, now: Optional[float] = None) -> Any:
        """Keep what WhaleMind reports as one memory of the kernel's.

        The report is stored as *reported* evidence with its source named, so
        no reader can mistake it for something the kernel observed. A name that
        differs from the kernel's is recorded with it; with ``strict`` it is
        refused, because then the two disagree about who they are.
        """
        report = self.report()
        name = self.reported_name()
        matches = None if name is None else name == str(kernel.name)
        if matches is False and strict:
            raise IdentityConflictError(
                f"the whale mind goes by {name!r} but this kernel is {kernel.name!r}; "
                "one agent has one name (pass strict=False to record the disagreement instead)"
            )
        return kernel.remember(
            {
                "text": "what the whale mind reports about itself",
                "source": "whale_mind",
                "identity_matches": matches,
                **report,
            },
            "episodic",
            origin="legacy",
            importance=0.4,
            confidence=0.6,
            actor="system",
            now=now,
        )
