"""Durable event log and checkpoints.

The log is the only source of truth. Two interchangeable backends are provided
and neither changes kernel semantics:

* ``sqlite`` (default) -- WAL journal, ``synchronous=FULL``; an append is one
  transaction, so a crash can never leave a half-committed record.
* ``jsonl``             -- one canonical-JSON record per line, readable with any
  text tool; a torn trailing line (crash mid-write) is removed on open.

Every record is hash-chained (see ``kernel/events.py``). ``EventStore`` verifies
the whole chain when it opens an existing log and refuses to continue on a
broken one. Whatever is wrong with a log -- a record that was edited or removed,
a line that cannot be parsed, a file that is not a database -- is reported as
one error type, :class:`ContinuityError`, and never as a ``KeyError`` from
somewhere inside a parser.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence

from laap_kernel.agi.common import canonical_json
from laap_kernel.agi.errors import ConfigError, ContinuityError
from laap_kernel.agi.kernel.events import EventRecord
from laap_kernel.agi.kernel.invariants import EventAppendInvariant
from laap_kernel.agi.version import KERNEL_VERSION

__all__ = ["CheckpointStore", "EventStore", "VerifyResult"]

LOG_FORMAT = 2
# ``\Z`` and not ``$``: ``$`` also matches just before a trailing newline, and a label names a file.
_LABEL_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}\Z")
_CHUNK = 1000


@dataclass
class VerifyResult:
    ok: bool
    checked: int
    first_bad_seq: int = 0
    reason: str = ""


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class EventBackend:
    """Storage interface; records are the dicts produced by ``EventRecord.to_dict``."""

    def append(self, records: Sequence[Dict[str, Any]]) -> None:
        raise NotImplementedError

    def iter_after(self, seq: int) -> Iterator[Dict[str, Any]]:
        raise NotImplementedError

    def count(self) -> int:
        raise NotImplementedError

    def max_seq(self) -> int:
        raise NotImplementedError

    def truncate_after(self, seq: int) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class MemoryBackend(EventBackend):
    """Ephemeral log for tests and for kernels that must not touch disk."""

    def __init__(self) -> None:
        self._records: List[Dict[str, Any]] = []
        self._lock = threading.RLock()

    def append(self, records: Sequence[Dict[str, Any]]) -> None:
        with self._lock:
            for record in records:
                if self._records and int(record["seq"]) != int(self._records[-1]["seq"]) + 1:
                    raise ContinuityError("memory log: non-contiguous sequence")
                self._records.append(json.loads(canonical_json(record)))

    def iter_after(self, seq: int) -> Iterator[Dict[str, Any]]:
        with self._lock:
            return iter([dict(r) for r in self._records if int(r["seq"]) > seq])

    def count(self) -> int:
        with self._lock:
            return len(self._records)

    def max_seq(self) -> int:
        with self._lock:
            return int(self._records[-1]["seq"]) if self._records else 0

    def truncate_after(self, seq: int) -> List[Dict[str, Any]]:
        with self._lock:
            removed = self._records[seq:] if seq < len(self._records) else []
            self._records = self._records[:seq]
            return removed

    def close(self) -> None:
        return None


class JsonlBackend(EventBackend):
    def __init__(self, path: Path, fsync: bool = True) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fsync = fsync
        self._lock = threading.RLock()
        self._repair_tail()

    def _repair_tail(self) -> None:
        """Drop a trailing fragment that was never terminated by a newline; refuse a line that is not JSON."""
        if not self.path.exists():
            return
        data = self.path.read_bytes()
        if data and not data.endswith(b"\n"):
            cut = data.rfind(b"\n")
            with self.path.open("r+b") as handle:
                handle.truncate(cut + 1)
                handle.flush()
                os.fsync(handle.fileno())
            data = data[: cut + 1]
        for number, line in enumerate(data.split(b"\n")):
            if not line.strip():
                continue
            try:
                int(json.loads(line)["seq"])
            except (ValueError, KeyError, TypeError, UnicodeDecodeError) as exc:
                raise ContinuityError(
                    f"a record in the event log at line {number + 1} of {self.path} cannot be read: {exc}"
                ) from exc

    def append(self, records: Sequence[Dict[str, Any]]) -> None:
        if not records:
            return
        blob = "".join(canonical_json(r) + "\n" for r in records).encode("utf-8")
        with self._lock, self.path.open("ab") as handle:
            handle.write(blob)
            handle.flush()
            if self._fsync:
                os.fsync(handle.fileno())

    def _last_line_seq(self) -> int:
        """Sequence number of the last line in the file, which another writer may have added.

        Only the end of the file is read, in growing windows until the last line
        fits. ``-1`` means the last line cannot be read: nothing may be appended
        until the log has been opened again.
        """
        try:
            size = self.path.stat().st_size
        except OSError:
            return 0
        if not size:
            return 0
        for window in (65_536, 1 << 20, size):
            with self._lock:
                try:
                    with self.path.open("rb") as handle:
                        handle.seek(max(0, size - window))
                        tail = handle.read()
                except OSError:
                    return 0
            lines = [line for line in tail.split(b"\n") if line.strip()]
            if not lines:
                return 0
            try:
                return int(json.loads(lines[-1].decode("utf-8"))["seq"])
            except (ValueError, KeyError, TypeError, UnicodeDecodeError):
                continue  # the last line is longer than the window: read more of the file
        return -1

    def iter_after(self, seq: int) -> Iterator[Dict[str, Any]]:
        with self._lock:
            if not self.path.exists():
                return
            with self.path.open("rb") as handle:
                for index, line in enumerate(handle):
                    if index < seq or not line.strip():
                        continue
                    yield json.loads(line)

    def count(self) -> int:
        # Sequence numbers are contiguous from 1, so the last one is also the number of records.
        return self.max_seq()

    def max_seq(self) -> int:
        return self._last_line_seq()

    def truncate_after(self, seq: int) -> List[Dict[str, Any]]:
        with self._lock:
            kept: List[bytes] = []
            removed: List[Dict[str, Any]] = []
            if self.path.exists():
                with self.path.open("rb") as handle:
                    for index, line in enumerate(handle):
                        if index < seq:
                            kept.append(line if line.endswith(b"\n") else line + b"\n")
                        elif line.strip():
                            removed.append(json.loads(line))
            tmp = self.path.with_name(f".{self.path.name}.tmp")
            with tmp.open("wb") as handle:
                handle.writelines(kept)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
            _fsync_dir(self.path.parent)
            return removed

    def close(self) -> None:
        return None


class SqliteBackend(EventBackend):
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None, timeout=30.0)
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=FULL")
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS events ("
                "seq INTEGER PRIMARY KEY, record_hash TEXT NOT NULL UNIQUE, record TEXT NOT NULL)"
            )
            self._conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            self._conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('format', ?)", (str(LOG_FORMAT),))
            stored = int(self._conn.execute("SELECT value FROM meta WHERE key = 'format'").fetchone()[0])
            if stored != LOG_FORMAT:
                raise ContinuityError(
                    f"the event log at {self.path} has format {stored}; this kernel reads format {LOG_FORMAT}. "
                    "Open it with the kernel version that wrote it."
                )
        except sqlite3.DatabaseError as exc:
            self._conn.close()
            raise ContinuityError(f"the event log at {self.path} cannot be opened: {exc}") from exc
        except BaseException:
            self._conn.close()
            raise

    def append(self, records: Sequence[Dict[str, Any]]) -> None:
        rows = [(int(r["seq"]), str(r["record_hash"]), canonical_json(r)) for r in records]
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                self._conn.executemany("INSERT INTO events(seq, record_hash, record) VALUES (?, ?, ?)", rows)
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def iter_after(self, seq: int) -> Iterator[Dict[str, Any]]:
        cursor_seq = int(seq)
        while True:
            with self._lock:
                rows = self._conn.execute(
                    "SELECT seq, record FROM events WHERE seq > ? ORDER BY seq LIMIT ?",
                    (cursor_seq, _CHUNK),
                ).fetchall()
            if not rows:
                return
            for row_seq, blob in rows:
                cursor_seq = int(row_seq)
                yield json.loads(blob)

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])

    def max_seq(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT MAX(seq) FROM events").fetchone()
            return int(row[0]) if row and row[0] is not None else 0

    def truncate_after(self, seq: int) -> List[Dict[str, Any]]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    "SELECT record FROM events WHERE seq > ? ORDER BY seq", (int(seq),)
                ).fetchall()
                self._conn.execute("DELETE FROM events WHERE seq > ?", (int(seq),))
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            return [json.loads(row[0]) for row in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class EventStore:
    """Hash-chained append-only log with a pluggable backend."""

    BACKENDS = ("memory", "jsonl", "sqlite")

    def __init__(
        self,
        state_dir: Optional[str] = None,
        backend: str = "sqlite",
        *,
        fsync: bool = True,
        verify: bool = True,
    ) -> None:
        if backend not in self.BACKENDS:
            raise ConfigError(f"unknown event backend {backend!r}; expected one of {self.BACKENDS}")
        self.backend_name = backend
        self.path: Optional[Path] = None
        if state_dir is None or backend == "memory":
            self._backend: EventBackend = MemoryBackend()
        elif backend == "sqlite":
            self.path = Path(state_dir) / "events.db"
            self._backend = SqliteBackend(self.path)
        else:
            self.path = Path(state_dir) / "events.jsonl"
            self._backend = JsonlBackend(self.path, fsync=fsync)
        self._lock = threading.RLock()
        self._last_seq = self._backend.max_seq()
        self._last_hash = ""
        self._last: Optional[EventRecord] = None
        if self._last_seq:
            if verify:
                self._verify_or_raise()
            # Chain new records to the last one that exists, whoever wrote it.
            self._adopt(self._tail())

    # -- internals -----------------------------------------------------------
    def _adopt(self, record: EventRecord) -> None:
        # A copy: what the log holds must not change when the caller reuses or edits the object it passed in.
        self._last = EventRecord.from_dict(record.to_dict())
        self._last_seq = record.seq
        self._last_hash = record.record_hash

    def _tail(self) -> EventRecord:
        """The last record in the backend (the store's ``last_seq`` may be stale by one call at most)."""
        tail = self._backend.iter_after(self._last_seq - 1)
        return self._record(next(tail))

    @staticmethod
    def _record(raw: Dict[str, Any]) -> EventRecord:
        """Read one stored record, or say plainly that the log is damaged."""
        try:
            return EventRecord.from_dict(raw)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            where = f" at seq {raw.get('seq')}" if isinstance(raw, dict) else ""
            raise ContinuityError(
                f"a record in the event log{where} cannot be read: {type(exc).__name__}: {exc}"
            ) from exc

    def _verify_or_raise(self) -> None:
        result = self.verify()
        if not result.ok:
            raise ContinuityError(f"event log failed verification at seq {result.first_bad_seq}: {result.reason}")

    # -- write ---------------------------------------------------------------
    def append(self, record: EventRecord) -> EventRecord:
        """Assign ``seq`` and hashes, then append durably. The only commit point."""
        with self._lock:
            found = self._backend.max_seq()
            if found != self._last_seq:
                raise ContinuityError(
                    f"the event log changed underneath this store (it last knew seq {self._last_seq}, "
                    f"the log ends at {found}); reopen the kernel on this state directory"
                )
            record.seq = self._last_seq + 1
            record.prev_hash = self._last_hash
            record.record_hash = ""
            record.record_hash = record.compute_hash()
            EventAppendInvariant().check_record(record, self._last)
            try:
                self._backend.append([record.to_dict()])
            except BaseException as exc:
                # Before anyone appends again, find out what the log really holds. A
                # record that landed although the call failed would otherwise sit
                # outside this store's idea of the log until the next boot.
                try:
                    result = self.verify()
                except Exception as broken:
                    raise ContinuityError(
                        f"the event log could not be read back after a failed append at seq {record.seq}: "
                        f"{type(broken).__name__}: {broken}"
                    ) from exc
                if not result.ok:
                    raise ContinuityError(
                        f"the event log failed verification at seq {result.first_bad_seq} "
                        f"after a failed append: {result.reason}"
                    ) from exc
                if result.checked != self._last_seq:
                    raise ContinuityError(
                        f"the append at seq {record.seq} reported a failure but is in the log; "
                        "reopen the kernel on this state directory"
                    ) from exc
                raise  # the append did not land: the log is as it was, and so is the caller's state
            self._adopt(record)
            return record

    def truncate_after(self, seq: int) -> List[EventRecord]:
        """Remove every record after ``seq``; the caller archives the returned list."""
        with self._lock:
            if seq < 0 or seq > self._last_seq:
                raise ContinuityError(f"cannot truncate to seq {seq} (last is {self._last_seq})")
            removed = [self._record(raw) for raw in self._backend.truncate_after(seq)]
            self._last = None
            self._last_seq = seq
            self._last_hash = ""
            if seq:
                self._adopt(self._tail())
            return removed

    # -- read ----------------------------------------------------------------
    def read(self, after_seq: int = 0, limit: Optional[int] = None) -> List[EventRecord]:
        out: List[EventRecord] = []
        if limit is not None and limit <= 0:
            return out
        for raw in self._backend.iter_after(after_seq):
            out.append(self._record(raw))
            if limit is not None and len(out) >= limit:
                break
        return out

    def last(self) -> Optional[EventRecord]:
        """The last record that went through this store, as a copy."""
        with self._lock:
            if self._last is None and self._last_seq:
                self._last = self._tail()
            return None if self._last is None else EventRecord.from_dict(self._last.to_dict())

    def count(self) -> int:
        with self._lock:
            return self._backend.count()

    @property
    def last_seq(self) -> int:
        return self._last_seq

    def verify(self) -> VerifyResult:
        """Check sequence continuity, per-record hashes, chain linkage and that every record can be read."""
        expected_seq = 1
        prev_hash = ""
        checked = 0
        for raw in self._backend.iter_after(0):
            checked += 1
            try:
                record = EventRecord.from_dict(raw)
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                return VerifyResult(False, checked, expected_seq, f"record cannot be read: {type(exc).__name__}: {exc}")
            if record.seq != expected_seq:
                return VerifyResult(False, checked, record.seq, f"expected seq {expected_seq}")
            if record.prev_hash != prev_hash:
                return VerifyResult(False, checked, record.seq, "prev_hash does not match chain")
            if record.compute_hash() != record.record_hash:
                return VerifyResult(False, checked, record.seq, "record hash mismatch")
            prev_hash = record.record_hash
            expected_seq += 1
        return VerifyResult(True, checked)

    def close(self) -> None:
        with self._lock:
            self._backend.close()


class CheckpointStore:
    """Atomic checkpoint files used only to speed up boot and to anchor rollbacks."""

    def __init__(self, directory: Optional[str] = None) -> None:
        self.directory = Path(directory) if directory else None
        self.last_error = ""
        if self.directory:
            self.directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def check_label(label: str) -> None:
        """Refuse a label that could not name a file (raised before anything is recorded)."""
        if not _LABEL_RE.match(label):
            raise ConfigError("checkpoint label must match [A-Za-z0-9_.-]{1,64}")

    @classmethod
    def _name(cls, label: Optional[str]) -> str:
        if label in (None, "", "latest"):
            return "latest.json"
        cls.check_label(label)
        return f"label-{label}.json"

    def save(self, payload: Dict[str, Any], label: Optional[str] = None) -> Optional[Path]:
        if not self.directory:
            return None
        target = self.directory / self._name(label)
        tmp = self.directory / f".{target.name}.tmp"
        blob = canonical_json(payload).encode("utf-8")
        with tmp.open("wb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        _fsync_dir(self.directory)
        return target

    def load(self, label: Optional[str] = None) -> Optional[Dict[str, Any]]:
        if not self.directory:
            return None
        path = self.directory / self._name(label)
        self.last_error = ""
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # A damaged checkpoint is not fatal: the log remains authoritative.
            self.last_error = f"{path.name}: {exc}"
            return None
        if not isinstance(payload, dict):
            self.last_error = f"{path.name}: not a checkpoint document"
            return None
        return payload

    def latest(self) -> Optional[Dict[str, Any]]:
        """The ``latest`` checkpoint, or ``None`` when there is none (or it is damaged)."""
        return self.load(None)

    def labels(self) -> List[str]:
        if not self.directory:
            return []
        names = [p.name for p in self.directory.glob("label-*.json")]
        return sorted(name[len("label-") : -len(".json")] for name in names)

    def payload(
        self, sequence: int, state: Dict[str, Any], projections: Dict[str, Any], saved_at: float
    ) -> Dict[str, Any]:
        """What a checkpoint holds. ``projections`` is kept for inspection only: see ``Continuity.replay``."""
        return {
            "format": LOG_FORMAT,
            "kernel_version": KERNEL_VERSION,
            "sequence": int(sequence),
            "saved_at": float(saved_at),
            "state": state,
            "projections": projections,
        }
