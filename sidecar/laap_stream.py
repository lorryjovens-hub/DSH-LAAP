"""Conscious Stream journal — durable experiential frames with a hash chain.

The model is replaceable; the stream is not. Each frame records one meaningful
moment (boot, gap, perception, intention, action result, reflection, sleep)
with time, affect, needs and context. Frames are append-only JSONL with a
``prev``/``digest`` chain, so continuity can be audited without trusting any
single process or model. This stores experiential summaries, not raw hidden
reasoning.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = "laap.stream.v1"
FRAME_KINDS = ("boot", "wake", "gap", "perception.user", "perception.tool",
               "intention.commit", "intention.close", "action", "action.result",
               "reflection", "summary", "sleep", "body.nociception", "body.error",
               "dynamics.cycle", "metacognition.gate", "belief.update")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def frame_digest(frame: Dict[str, Any]) -> str:
    body = {key: value for key, value in frame.items() if key != "digest"}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


class ConsciousStreamJournal:
    """Append-only journal of experience frames."""

    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "stream"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "frames.jsonl"
        self.count = 0
        self.last_frame: Optional[Dict[str, Any]] = None
        self.last_digest = ""
        self.error = ""
        self._tail: List[Dict[str, Any]] = []
        self._load_tail()

    def _load_tail(self) -> None:
        if not self.path.exists():
            return
        try:
            lines = [line for line in self.path.read_text(encoding="utf-8").splitlines()
                     if line.strip()]
            self.count = len(lines)
            for line in lines[-40:]:
                try:
                    frame = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(frame, dict):
                    self._tail.append(frame)
            self._tail = self._tail[-40:]
            if self._tail:
                self.last_frame = self._tail[-1]
                self.last_digest = str(self.last_frame.get("digest") or "")
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    def append(self, kind: str, content: str, *, affect: Optional[Dict[str, Any]] = None,
               needs: Optional[Dict[str, float]] = None, attention: str = "",
               self_presence: Optional[float] = None, salience: float = 0.5,
               source: str = "self", model_id: str = "", session_id: str = "",
               meta: Optional[Dict[str, Any]] = None,
               ts: Optional[float] = None) -> Optional[Dict[str, Any]]:
        now = float(ts if ts is not None else time.time())
        affect_out = affect if isinstance(affect, dict) else {}
        needs_out = {}
        if isinstance(needs, dict):
            for key, value in needs.items():
                try:
                    needs_out[str(key)] = round(float(value), 3)
                except (TypeError, ValueError):
                    continue
        frame: Dict[str, Any] = {
            "schema": SCHEMA,
            "seq": self.count + 1,
            "ts": round(now, 3),
            "kind": str(kind or "action")[:40],
            "content": str(content or "")[:600],
            "affect": {str(k): affect_out[k] for k in ("valence", "arousal", "emotion")
                       if k in affect_out},
            "needs": needs_out,
            "attention": str(attention or "")[:40],
            "salience": round(max(0.0, min(1.0, float(salience or 0.5))), 3),
            "source": str(source or "self")[:30],
            "model_id": str(model_id or "")[:80],
            "session_id": str(session_id or "")[:80],
            "prev": self.last_digest,
            "meta": meta if isinstance(meta, dict) else {},
        }
        if self_presence is not None:
            try:
                frame["self_presence"] = round(float(self_presence), 3)
            except (TypeError, ValueError):
                pass
        frame["digest"] = frame_digest(frame)
        line = json.dumps(frame, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")) + "\n"
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
            self.count += 1
            self.last_frame = frame
            self.last_digest = frame["digest"]
            self._tail = (self._tail + [frame])[-40:]
            return frame
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return None

    def recent(self, limit: int = 5, kinds: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        limit = max(1, min(100, int(limit or 5)))
        count = self.count
        if count <= len(self._tail):
            items = list(self._tail)
        else:
            items = []
            try:
                lines = [line for line in self.path.read_text(encoding="utf-8").splitlines()
                         if line.strip()][-max(limit * 4, 40):]
                for line in lines:
                    try:
                        obj = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    if isinstance(obj, dict):
                        items.append(obj)
            except Exception as exc:  # noqa: BLE001
                self.error = repr(exc)
        if kinds:
            wanted = {str(k) for k in kinds}
            items = [item for item in items if item.get("kind") in wanted]
        return items[-limit:]

    def gap_hours(self, now: Optional[float] = None) -> float:
        if not self.last_frame:
            return 0.0
        try:
            return max(0.0, float(now if now is not None else time.time())
                       - float(self.last_frame.get("ts") or 0.0)) / 3600.0
        except (TypeError, ValueError):
            return 0.0

    def summary(self) -> Dict[str, Any]:
        size = 0
        try:
            size = self.path.stat().st_size if self.path.exists() else 0
        except Exception:  # noqa: BLE001
            pass
        last = None
        if self.last_frame:
            last = {"seq": self.last_frame.get("seq"), "kind": self.last_frame.get("kind"),
                    "ts": self.last_frame.get("ts"), "content": self.last_frame.get("content"),
                    "digest": self.last_frame.get("digest")}
        return {"available": True, "schema": SCHEMA, "frames": self.count,
                "path": str(self.path), "bytes": size, "chain_tip": self.last_digest[:16],
                "last": last, "error": self.error}

    def verify_chain(self) -> Dict[str, Any]:
        """Verify seq, prev links and per-frame digests over the whole journal."""
        errors: List[str] = []
        seq = 0
        prev = ""
        tip = ""
        if not self.path.exists():
            return {"ok": True, "entries": 0, "tip": "", "errors": []}
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "entries": 0, "tip": "", "errors": [repr(exc)]}
        for lineno, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                frame = json.loads(line)
            except Exception:  # noqa: BLE001
                errors.append(f"line {lineno}: invalid json")
                break
            if not isinstance(frame, dict):
                errors.append(f"line {lineno}: not an object")
                break
            if frame.get("seq") != seq + 1:
                errors.append(f"line {lineno}: seq mismatch")
            if frame.get("prev") != prev:
                errors.append(f"line {lineno}: prev mismatch")
            expected = str(frame.get("digest") or "")
            if expected != frame_digest(frame):
                errors.append(f"line {lineno}: digest mismatch")
            seq = int(frame.get("seq") or seq + 1)
            prev = expected
            tip = expected
        return {"ok": not errors, "entries": seq, "tip": tip, "errors": errors[:20]}
