"""Continuity: replay, checkpoints and rollback (design doc §4).

The event log is the only source of truth. This module turns a log back into a
state and its ledgers:

* **replay** folds every record's ``ops`` onto the canonical base state and its
  ``writes`` onto fresh ledgers, verifying after each record that the rebuilt
  state hashes to the value the record committed;
* a **checkpoint** may start the replay of the hot state later for long logs,
  but only after the state's hash has been matched against the record it claims
  to follow, so a damaged or edited checkpoint cannot silently change the result;
* the **ledgers** (memories, life events, agency records, lineage) are not
  covered by that hash, so they are always rebuilt from the log's ``writes`` --
  the checkpoint's copy of them is kept for inspection and never trusted;
* **rollback** archives the records it removes before truncating the log.
"""

from __future__ import annotations

import copy
import os
from typing import Any, Dict, List, Optional, Tuple

from laap_kernel.agi.common import canonical_json, sha256_text
from laap_kernel.agi.errors import ContinuityError
from laap_kernel.agi.kernel.events import EventRecord
from laap_kernel.agi.kernel.invariants import EventAppendInvariant
from laap_kernel.agi.kernel.ops import apply_ops
from laap_kernel.agi.kernel.projections import Projections
from laap_kernel.agi.kernel.state import CognitiveState, canonical_base
from laap_kernel.agi.kernel.store import CheckpointStore, EventStore
from laap_kernel.agi.version import KERNEL_VERSION

__all__ = ["LOG_FORMAT", "Continuity"]

LOG_FORMAT = 2


class Continuity:
    def __init__(
        self,
        store: EventStore,
        checkpoints: CheckpointStore,
        projections: Projections,
        *,
        checkpoint_threshold: int = 4096,
        archive_limit: int = 10_000,
    ) -> None:
        self.store = store
        self.checkpoints = checkpoints
        self.projections = projections
        # Below this many records a full replay is cheaper than trusting a checkpoint file.
        self.checkpoint_threshold = max(int(checkpoint_threshold), 0)
        self.archive_limit = max(int(archive_limit), 1)
        self._memory_archive: List[Dict[str, Any]] = []

    # -- replay -----------------------------------------------------------------
    def replay(
        self, *, upto: Optional[int] = None, use_checkpoint: bool = True
    ) -> Tuple[CognitiveState, int, Dict[str, Any]]:
        """Rebuild the state and ledgers from the log, up to ``upto`` (default: the end)."""
        total = self.store.count()
        target = total if upto is None else max(0, min(int(upto), total))
        doc: Dict[str, Any] = canonical_base()
        start = 0
        from_checkpoint = False
        if use_checkpoint and target >= self.checkpoint_threshold:
            try:
                start, doc, from_checkpoint = self._checkpoint_start(target)
            except Exception:
                # The log is the only source of truth: whatever is wrong with a
                # checkpoint file, the answer is to replay the log in full.
                start, doc, from_checkpoint = 0, canonical_base(), False
        self.projections.load(None)  # ledgers are rebuilt purely from the log
        previous: Optional[EventRecord] = None
        for record in self.store.read(limit=start):
            # Before the checkpoint: only the chain and the ledger writes matter.
            EventAppendInvariant.check_record(record, previous)
            self.projections.apply_raw(record.writes)
            previous = record
        for record in self.store.read(after_seq=start, limit=target - start):
            EventAppendInvariant.check_record(record, previous)
            doc = apply_ops(doc, record.ops)
            rebuilt = CognitiveState.from_snapshot(doc).state_hash()
            if rebuilt != record.state_after:
                raise ContinuityError(
                    f"replay diverged at seq {record.seq}: rebuilt state does not match the committed hash"
                )
            self.projections.apply_raw(record.writes)
            previous = record
        return (
            CognitiveState.from_snapshot(doc),
            target,
            {
                "total": total,
                "replayed": target - start,
                "from_checkpoint": from_checkpoint,
            },
        )

    def _checkpoint_start(self, target: int) -> Tuple[int, Dict[str, Any], bool]:
        """Where a matching ``latest`` checkpoint would let the replay start.

        The checkpoint's state is used only if its hash equals the one committed
        in the record it claims to follow. Its ledgers are not used at all.
        """
        payload = self.checkpoints.latest()
        if not payload or payload.get("format") != LOG_FORMAT or not isinstance(payload.get("state"), dict):
            return 0, canonical_base(), False
        sequence = int(payload.get("sequence", -1))
        if sequence < 0 or sequence > target:
            return 0, canonical_base(), False
        doc = copy.deepcopy(payload["state"])
        if sequence > 0:
            head = self.store.read(sequence - 1, 1)
            if not head or CognitiveState.from_snapshot(doc).state_hash() != head[0].state_after:
                return 0, canonical_base(), False  # checkpoint does not match the log: ignore it
        return sequence, doc, True

    # -- checkpoints --------------------------------------------------------------
    def save(
        self,
        state: CognitiveState,
        *,
        label: Optional[str] = None,
        now: float = 0.0,
    ) -> Dict[str, Any]:
        payload = self.checkpoints.payload(self.store.last_seq, state.snapshot(), self.projections.to_dict(), now)
        payload["kernel_version"] = KERNEL_VERSION
        path = self.checkpoints.save(payload, label)
        return {
            "label": label or "latest",
            "sequence": payload["sequence"],
            "path": str(path) if path else None,
            "ledger_counts": self.projections.counts(),
        }

    def latest(self) -> Optional[Dict[str, Any]]:
        return self.checkpoints.latest()

    # -- archive --------------------------------------------------------------------
    def archive(self, records: List[EventRecord], *, now: float, reason: str) -> Dict[str, Any]:
        """Keep the records a rollback removes; nothing is ever discarded silently."""
        blobs = [record.to_dict() for record in records]
        digest = canonical_json(blobs)
        if self.checkpoints.directory:
            directory = self.checkpoints.directory / "archive"
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / f"rollback-{int(now * 1000):020d}.json"
            index = 1
            while target.exists():  # two rollbacks in the same millisecond must not overwrite each other
                target = directory / f"rollback-{int(now * 1000):020d}-{index}.json"
                index += 1
            tmp = target.with_name(f".{target.name}.tmp")
            text = canonical_json({"reason": reason, "archived_at": now, "records": blobs})
            with tmp.open("w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, target)
            location: Optional[str] = str(target)
        else:
            self._memory_archive.extend(blobs)
            overflow = len(self._memory_archive) - self.archive_limit
            if overflow > 0:
                del self._memory_archive[:overflow]
            location = None
        return {
            "records": len(blobs),
            "location": location,
            "first_seq": blobs[0]["seq"] if blobs else None,
            "last_seq": blobs[-1]["seq"] if blobs else None,
            "sha256": sha256_text(digest),
        }

    def memory_archive(self) -> List[Dict[str, Any]]:
        """Records archived by rollbacks of an in-memory kernel (tests and sandboxes)."""
        return copy.deepcopy(self._memory_archive)
