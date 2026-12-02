"""World model bridge.

The kernel keeps its own experience table (``kernel/prediction.py``). A
``WorldAdapter`` adds what an external world model can contribute -- a legacy
LAAP module, a simulator, a robot state provider -- without letting it become a
second source of truth: everything here is read-only unless the host passes a
legacy object that exposes ``observe``/``update``.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

__all__ = ["NullWorldModel", "WorldAdapter"]


class WorldAdapter:
    def __init__(self, legacy: Optional[Any] = None) -> None:
        self.legacy = legacy

    # -- helpers --------------------------------------------------------------
    def _call(self, names: tuple, *args: Any, default: Any = None) -> Any:
        if self.legacy is None:
            return default
        for name in names:
            fn = getattr(self.legacy, name, None)
            if callable(fn):
                try:
                    return fn(*args)
                except Exception:
                    return default
        return default

    def available(self) -> bool:
        return self.legacy is not None

    # -- interface ------------------------------------------------------------
    def snapshot(self) -> Dict[str, Any]:
        """Current world facts as a JSON-compatible dict."""
        out = self._call(("get_state", "snapshot", "state"), default={})
        return out if isinstance(out, dict) else {"value": out}

    def estimate(self, action: Any) -> Optional[Dict[str, Any]]:
        """What the *external* model expects of ``action``; ``None`` when it has no predictor.

        Unlike :meth:`predict` this never falls back to the action's own declared
        effects, so the kernel can tell "an outside model said so" from "the
        action claims so".
        """
        if self.legacy is None:
            return None
        payload = action.to_dict() if hasattr(action, "to_dict") else dict(action or {})
        out = self._call(("predict", "predict_effects"), payload, default=None)
        return out if isinstance(out, dict) else None

    def predict(self, action: Any) -> Dict[str, Any]:
        """Expected effects of ``action`` (dict or object with ``to_dict``).

        Without an external predictor this is the action's own declared
        expectation, which is why planning should prefer :meth:`estimate`.
        """
        payload = action.to_dict() if hasattr(action, "to_dict") else dict(action or {})
        out = self._call(("predict", "predict_effects"), payload, default=None)
        if isinstance(out, dict):
            return out
        return dict(payload.get("expected_effects", {}) or {})

    def observe(self, observation: Dict[str, Any]) -> None:
        """Let the external model learn from an outcome (no-op by default)."""
        self._call(("update_from_observation", "observe", "update"), observation, default=None)

    def conditions(self) -> Dict[str, bool]:
        """Boolean preconditions the world currently reports (e.g. ``network_online``)."""
        out = self._call(("conditions", "preconditions", "get_conditions"), default={})
        if not isinstance(out, dict):
            return {}
        return {str(k): bool(v) for k, v in out.items()}


class NullWorldModel(WorldAdapter):
    """No external world: the kernel's own experience table is all there is."""
