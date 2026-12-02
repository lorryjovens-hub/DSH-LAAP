"""Append-only projections rebuilt from event ``writes``.

Memory items, life events, agency records and identity lineage are ledgers:
they only ever grow (bounded by retention) and are never part of the hot state
diff. A transition that wants to add to a ledger returns ``LedgerOp`` entries in
its ``StateDelta``; the engine applies them to the projections only after the
event is durably appended, so a failed transition never leaves a half-written
ledger behind.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
from typing import Any, Callable, Dict, ItemsView, List, Optional, Tuple

from laap_kernel.agi.errors import ContinuityError

Factory = Callable[[Dict[str, Any]], Any]
Dumper = Callable[[Any], Dict[str, Any]]


def _dict_factory(data: Dict[str, Any]) -> Any:
    return data


def _generic_dumper(item: Any) -> Dict[str, Any]:
    if is_dataclass(item) and not isinstance(item, type):
        return asdict(item)
    return dict(item)


@dataclass
class LedgerOp:
    ledger: str
    op: str  # "append" | "update"
    key: str
    data: Dict[str, Any]

    def __post_init__(self) -> None:
        if self.op not in ("append", "update"):
            raise ValueError(f"unknown ledger op: {self.op!r}")


class Ledger:
    def __init__(
        self,
        name: str,
        max_items: int = 100_000,
        factory: Factory = _dict_factory,
        dumper: Dumper = _generic_dumper,
    ) -> None:
        self.name = name
        self.max_items = max(int(max_items), 1)
        self._factory = factory
        self._dumper = dumper
        self._items: Dict[str, Any] = {}

    def apply(self, op: LedgerOp) -> None:
        if op.op == "append":
            self._items[op.key] = self._factory(dict(op.data))
        else:
            if op.key not in self._items:
                raise ContinuityError(f"ledger '{self.name}': update of unknown key {op.key!r}")
            merged = self._dumper(self._items[op.key])
            merged.update(op.data)
            self._items[op.key] = self._factory(merged)
        self._evict()

    def _evict(self) -> None:
        while len(self._items) > self.max_items:
            self._items.pop(next(iter(self._items)))

    def get(self, key: str) -> Any:
        return self._items.get(key)

    def values(self) -> List[Any]:
        return list(self._items.values())

    def items(self) -> ItemsView[str, Any]:
        return self._items.items()

    def __len__(self) -> int:
        return len(self._items)

    def __contains__(self, key: object) -> bool:
        return key in self._items

    def to_list(self) -> List[Dict[str, Any]]:
        return [self._dumper(value) for value in self._items.values()]

    def load(self, entries: List[Dict[str, Any]], key_field: str) -> None:
        self._items = {str(entry[key_field]): self._factory(dict(entry)) for entry in entries}
        self._evict()


class Projections:
    """Container of ledgers with typed factories, serializable as a whole."""

    def __init__(self) -> None:
        self._ledgers: Dict[str, Ledger] = {}
        self._keys: Dict[str, str] = {}

    def register(
        self,
        name: str,
        *,
        key_field: str,
        max_items: int = 100_000,
        factory: Factory = _dict_factory,
        dumper: Dumper = _generic_dumper,
    ) -> Ledger:
        ledger = Ledger(name, max_items=max_items, factory=factory, dumper=dumper)
        self._ledgers[name] = ledger
        self._keys[name] = key_field
        return ledger

    def ledger(self, name: str) -> Ledger:
        try:
            return self._ledgers[name]
        except KeyError as exc:
            raise KeyError(f"unknown ledger: {name!r}") from exc

    @property
    def names(self) -> Tuple[str, ...]:
        return tuple(self._ledgers)

    def validate(self, ops: List[LedgerOp]) -> Optional[str]:
        """Return the first reason this batch could not be applied, or ``None``.

        Called before commit so that a bad ledger write rejects the transition
        instead of failing after the event is already durable.
        """
        seen: set = set()
        for op in ops:
            ledger = self._ledgers.get(op.ledger)
            if ledger is None:
                return f"unknown ledger {op.ledger!r}"
            if op.op == "append":
                if op.key in ledger or op.key in seen:
                    return f"ledger {op.ledger!r} already holds key {op.key!r}"
                seen.add(op.key)
            elif op.key not in ledger and op.key not in seen:
                return f"ledger {op.ledger!r} has no entry {op.key!r} to update"
        return None

    def apply(self, ops: List[LedgerOp]) -> int:
        # Validate first so a malformed batch never applies halfway.
        for op in ops:
            if op.ledger not in self._ledgers:
                raise ContinuityError(f"unknown ledger in write: {op.ledger!r}")
        for op in ops:
            self._ledgers[op.ledger].apply(op)
        return len(ops)

    def apply_raw(self, writes: List[Dict[str, Any]]) -> int:
        """Apply ledger writes in their logged (dict) form; used by replay."""
        return self.apply(
            [LedgerOp(str(w["ledger"]), str(w["op"]), str(w["key"]), dict(w.get("data") or {})) for w in writes]
        )

    def to_dict(self) -> Dict[str, List[Dict[str, Any]]]:
        return {name: ledger.to_list() for name, ledger in self._ledgers.items()}

    def load(self, data: Optional[Dict[str, List[Dict[str, Any]]]]) -> None:
        for name, ledger in self._ledgers.items():
            entries = (data or {}).get(name) or []
            ledger.load(entries, self._keys[name])

    def counts(self) -> Dict[str, int]:
        return {name: len(ledger) for name, ledger in self._ledgers.items()}
