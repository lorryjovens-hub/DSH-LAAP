"""Working memory: a small, capacity-bounded buffer of attended items.

The buffer lives in ``state.workspace`` as a list of plain dicts. Every method
takes the state explicitly, so the manager itself holds no canonical data and a
restored kernel resumes with exactly the workspace it had.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

from laap_kernel.agi.common import clamp, new_id
from laap_kernel.agi.kernel.state import CognitiveState

__all__ = ["WorkingMemory", "WorkspaceItem"]

ITEM_KINDS = ("perception", "goal", "plan", "memory", "error", "system", "note")


def WorkspaceItem(
    kind: str,
    content: Dict[str, Any],
    *,
    salience: float = 0.5,
    now: float = 0.0,
    goal_id: str = "",
    pinned: bool = False,
    item_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build one workspace entry (a plain dict so it hashes and replays exactly)."""
    if kind not in ITEM_KINDS:
        raise ValueError(f"unknown workspace item kind {kind!r}")
    return {
        "item_id": item_id or new_id("wp", 10),
        "kind": kind,
        "salience": clamp(salience),
        "created_at": float(now),
        "last_used": float(now),
        "goal_id": goal_id,
        "pinned": bool(pinned),
        "content": dict(content),
    }


def _chunk(content: Dict[str, Any], max_chars: int) -> Dict[str, Any]:
    """Keep large payloads from flooding a buffer that is meant to be small."""
    if max_chars <= 0:
        return dict(content)
    out: Dict[str, Any] = {}
    for key, value in content.items():
        if isinstance(value, str) and len(value) > max_chars:
            out[key] = value[:max_chars] + "…"
        else:
            out[key] = value
    return out


class WorkingMemory:
    def __init__(self, capacity: int = 7, max_chars: int = 500) -> None:
        self.capacity = max(int(capacity), 1)
        self.max_chars = int(max_chars)

    # -- reading ------------------------------------------------------------
    def items(self, state: CognitiveState) -> List[Dict[str, Any]]:
        return list(state.workspace)

    def get(self, state: CognitiveState, item_id: str) -> Optional[Dict[str, Any]]:
        for item in state.workspace:
            if item.get("item_id") == item_id:
                return item
        return None

    def focus(self, state: CognitiveState) -> Optional[Dict[str, Any]]:
        """The item in attention: ``state.attention_target`` when still present."""
        target = self.get(state, state.attention_target)
        if target is not None:
            return target
        return max(state.workspace, key=lambda i: i.get("salience", 0.0), default=None)

    def by_kind(self, state: CognitiveState, kind: str) -> List[Dict[str, Any]]:
        return [item for item in state.workspace if item.get("kind") == kind]

    def select(self, state: CognitiveState, tokens: Iterable[str], limit: int = 3) -> List[Dict[str, Any]]:
        """Return up to ``limit`` items ranked by salience and token overlap."""
        wanted = set(tokens)
        scored = []
        for item in state.workspace:
            overlap = len(wanted & set(item.get("content", {}).get("tokens", [])))
            scored.append((item.get("salience", 0.0) + 0.25 * overlap, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:limit]]

    # -- writing (inside a transition, on the working copy) -----------------
    def add(
        self,
        state: CognitiveState,
        kind: str,
        content: Dict[str, Any],
        *,
        salience: float = 0.5,
        now: float = 0.0,
        goal_id: str = "",
        pinned: bool = False,
        item_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Insert an item, evicting the least salient unpinned one if needed.

        ``item_id`` gives the item a stable identity (``goal_<id>``,
        ``confirm_<action_id>`` ...), so a later update replaces the item
        instead of adding a second copy. Returns the inserted item, or ``None``
        when the buffer is full of higher-salience items (the information was
        simply not attended to).
        """
        item = WorkspaceItem(
            kind,
            _chunk(content, self.max_chars),
            salience=salience,
            now=now,
            goal_id=goal_id,
            pinned=pinned,
            item_id=item_id,
        )
        buffer = state.workspace
        if item_id:
            for index, existing in enumerate(buffer):
                if existing.get("item_id") == item_id:
                    item["created_at"] = existing.get("created_at", item["created_at"])
                    buffer[index] = item  # same identity: replace, never duplicate
                    return item
        if len(buffer) < self.capacity:
            buffer.append(item)
            return item
        candidates = [(i.get("salience", 0.0), index) for index, i in enumerate(buffer) if not i.get("pinned")]
        if not candidates or (candidates and min(candidates)[0] >= item["salience"]):
            return None
        _, victim = min(candidates, key=lambda pair: pair[0])
        buffer.pop(victim)
        buffer.append(item)
        return item

    def touch(self, state: CognitiveState, item_id: str, now: float, boost: float = 0.05) -> None:
        for item in state.workspace:
            if item.get("item_id") == item_id:
                item["last_used"] = float(now)
                item["salience"] = clamp(item.get("salience", 0.0) + float(boost))
                return

    def decay(self, state: CognitiveState, factor: float = 0.98) -> None:
        """Salience decays each tick unless refreshed by use."""
        factor = clamp(factor, 0.0, 1.0)
        kept: List[Dict[str, Any]] = []
        for item in state.workspace:
            salience = item.get("salience", 0.0) * factor
            if salience < 0.02 and not item.get("pinned"):
                continue  # below threshold: dropped out of working memory
            item["salience"] = salience
            kept.append(item)
        state.workspace[:] = kept

    def drop(self, state: CognitiveState, item_id: str) -> bool:
        before = len(state.workspace)
        state.workspace[:] = [i for i in state.workspace if i.get("item_id") != item_id]
        return len(state.workspace) != before

    def clear(self, state: CognitiveState) -> None:
        state.workspace[:] = [i for i in state.workspace if i.get("pinned")]
