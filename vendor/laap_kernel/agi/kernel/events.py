"""Events and hash-chained event records.

An ``EventRecord`` carries the *operations* that changed the hot state, so the
log alone can rebuild any state. ``record_hash`` covers every field except
itself and is chained through ``prev_hash``: editing, removing or reordering a
record breaks the chain and is detected on open.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List

from laap_kernel.agi.common import canonical_json, new_event_id, sha256_text
from laap_kernel.agi.kernel.ops import Op

__all__ = ["CognitiveEvent", "EventRecord", "EventType"]


def _copy_write(write: Any) -> Dict[str, Any]:
    """Ledger write as stored in the log: ``{ledger, op, key, data}``."""
    if isinstance(write, dict):
        return {
            "ledger": str(write["ledger"]),
            "op": str(write["op"]),
            "key": str(write["key"]),
            "data": dict(write.get("data") or {}),
        }
    ledger, op, key, data = write.ledger, write.op, write.key, write.data
    return {"ledger": str(ledger), "op": str(op), "key": str(key), "data": dict(data or {})}


class EventType(str, Enum):
    GENESIS = "genesis"
    PERCEIVE = "perceive"
    ATTEND = "attend"
    RECALL = "recall"
    PREDICT = "predict"
    GOAL_CREATE = "goal_create"
    GOAL_UPDATE = "goal_update"
    PLAN = "plan"
    ACT = "act"
    OBSERVE = "observe"
    ERROR = "prediction_error"
    REFLECT = "reflect"
    MEMORY_CONSOLIDATE = "memory_consolidate"
    MEMORY_WRITE = "memory_write"
    MEMORY_REVISE = "memory_revise"
    IDENTITY_UPDATE = "identity_update"
    POLICY_CHANGE = "policy_change"
    EMBODIMENT_CHANGE = "embodiment_change"
    MODEL_SWITCH = "model_switch"
    WORLD_CHANGE = "world_change"
    CHECKPOINT = "checkpoint"
    RECOVERY = "recovery"
    GOVERNANCE_BLOCK = "governance_block"
    CONFIRM = "confirm"
    LIFECYCLE = "lifecycle"
    EVOLUTION = "evolution"
    MIGRATE = "migrate"


def _parent_id(value: object) -> str:
    """The id of the parent event. A record or event handed over in place of its id is accepted."""
    if isinstance(value, str):
        return value
    direct = getattr(value, "event_id", None)
    if isinstance(direct, str):
        return direct
    nested = getattr(getattr(value, "event", None), "event_id", None)
    if isinstance(nested, str):
        return nested
    raise TypeError("parent_event_id must be an event id")


@dataclass
class CognitiveEvent:
    type: EventType
    payload: Dict[str, Any] = field(default_factory=dict)
    actor: str = "kernel"
    event_id: str = field(default_factory=new_event_id)
    parent_event_id: str = ""
    timestamp: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        self.type = EventType(self.type)
        self.parent_event_id = _parent_id(self.parent_event_id)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type.value,
            "payload": self.payload,
            "actor": self.actor,
            "event_id": self.event_id,
            "parent_event_id": self.parent_event_id,
            "timestamp": self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> CognitiveEvent:
        return cls(
            type=EventType(str(data["type"])),
            payload=dict(data.get("payload") or {}),
            actor=str(data.get("actor", "kernel")),
            event_id=str(data.get("event_id", "")),
            parent_event_id=str(data.get("parent_event_id", "")),
            timestamp=float(data.get("timestamp", 0.0)),
        )


@dataclass
class EventRecord:
    """One committed transition.

    ``ops`` rebuilds the hot state; ``writes`` (ledger operations) rebuild the
    memory, life-event, agency and lineage ledgers. Together they are enough to
    reconstruct a kernel from the log alone.
    """

    event: CognitiveEvent
    ops: List[Op] = field(default_factory=list)
    writes: List[Dict[str, Any]] = field(default_factory=list)
    state_delta: Dict[str, Any] = field(default_factory=dict)
    evidence: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    policy_verdict: Dict[str, Any] = field(default_factory=dict)
    state_before: str = ""
    state_after: str = ""
    seq: int = 0
    prev_hash: str = ""
    record_hash: str = ""

    def hash_payload(self) -> str:
        data = self.to_dict()
        data.pop("record_hash", None)
        return canonical_json(data)

    def compute_hash(self) -> str:
        return sha256_text(self.hash_payload())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq": self.seq,
            "event": self.event.to_dict(),
            "ops": [dict(op) for op in self.ops],
            "writes": [_copy_write(write) for write in self.writes],
            "state_delta": dict(self.state_delta),
            "evidence": dict(self.evidence),
            "confidence": self.confidence,
            "policy_verdict": dict(self.policy_verdict),
            "state_before": self.state_before,
            "state_after": self.state_after,
            "prev_hash": self.prev_hash,
            "record_hash": self.record_hash,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> EventRecord:
        return cls(
            event=CognitiveEvent.from_dict(data["event"]),
            ops=[dict(op) for op in data.get("ops") or []],
            writes=[_copy_write(write) for write in data.get("writes") or []],
            state_delta=dict(data.get("state_delta") or {}),
            evidence=dict(data.get("evidence") or {}),
            confidence=float(data.get("confidence", 1.0)),
            policy_verdict=dict(data.get("policy_verdict") or {}),
            state_before=str(data.get("state_before", "")),
            state_after=str(data.get("state_after", "")),
            seq=int(data.get("seq", 0)),
            prev_hash=str(data.get("prev_hash", "")),
            record_hash=str(data.get("record_hash", "")),
        )
