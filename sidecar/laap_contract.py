"""Canonical six-segment LAAP state contract + verifiable transition ledger.

One deterministic projection of the sidecar state, versioned and compact:

    identity (I)     who persists across models, sessions and devices
    memory   (M)     memory layer counts + provenance summary
    world    (W)     world-model / belief summary
    goals    (G)     needs, urgencies, pending intention, commitments, purpose
    body     (B)     attached bodies and capability summary
    constraints (C)  values, boundaries, host-mediated authority, kernel status

The contract is not a new brain: it is the shared boundary the LLM, tools,
bodies and future runtimes can talk to. ``TransitionLog`` stores a hash-chained
journal of contract digests plus the latest canonical contract, so a state can
be audited and replayed without trusting any single process.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = "laap.state.v1"
SEGMENTS = ("identity", "memory", "world", "goals", "body", "constraints")


def canonical_json(obj: Any) -> str:
    """Stable JSON used for hashing and persistence."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def digest(obj: Any) -> str:
    """SHA-256 of the canonical JSON form."""
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def _num(value: Any, digits: int = 4) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return round(number, digits)


def _count(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, (list, dict, tuple, set, str)):
        return len(value)
    return 0


def project(state: Any, *, body: Any = None, kernels: Any = None,
            provenance: Any = None, vault: Any = None,
            values: Any = None) -> Dict[str, Any]:
    """Project a sidecar state (or persisted payload) into the six-segment contract."""
    state = state if isinstance(state, dict) else {}
    persona = state.get("persona") if isinstance(state.get("persona"), dict) else {}
    identity_raw = state.get("identity") if isinstance(state.get("identity"), dict) else {}
    identity = {
        "agent": persona.get("name") or state.get("name"),
        "archetype": persona.get("archetype") or state.get("archetype"),
        "origin": persona.get("origin") or state.get("origin"),
        "born_at": persona.get("born_at") or state.get("born_at"),
        "anchor": identity_raw.get("anchor") or persona.get("anchor") or state.get("anchor"),
        "fingerprint": (identity_raw.get("anchor_fingerprint")
                        or identity_raw.get("fingerprint") or state.get("fingerprint")),
        "continuity": state.get("continuity"),
        "turns": state.get("turns"),
    }

    memory_raw = state.get("memory") if isinstance(state.get("memory"), dict) else {}
    mext = state.get("memory_ext") or state.get("memory_maintenance") or {}
    if not isinstance(mext, dict):
        mext = {}
    vault_raw = vault if isinstance(vault, dict) else (
        memory_raw.get("vault") if isinstance(memory_raw.get("vault"), dict) else {}
    )
    vault_out = {key: vault_raw.get(key) for key in ("available", "entries", "by_type")
                 if key in vault_raw}
    memory = {
        "episodic": _count(memory_raw.get("episodic")),
        "facts": _count(memory_raw.get("facts")),
        "skills": _count(memory_raw.get("skills")),
        "vault": vault_out,
        "consolidation_count": int(mext.get("consolidation_count") or 0),
        "forgotten_count": int(mext.get("forgotten_count") or 0),
        "provenance": provenance if isinstance(provenance, dict) else {},
    }

    world_raw = state.get("world") if isinstance(state.get("world"), dict) else {}
    world = {
        "entities": _count(world_raw.get("entities")),
        "relations": _count(world_raw.get("relations")),
        "notes": _count(world_raw.get("notes")),
    }

    psi = state.get("psi") if isinstance(state.get("psi"), dict) else {}
    core = state.get("core") if isinstance(state.get("core"), dict) else {}
    needs_raw = psi.get("needs") or state.get("needs") or core.get("needs") or {}
    needs = {}
    if isinstance(needs_raw, dict):
        for key, value in needs_raw.items():
            number = _num(value)
            if number is not None:
                needs[str(key)] = number
    urg_raw = core.get("urgencies") if isinstance(core.get("urgencies"), dict) else {}
    urgencies = {}
    for key, value in urg_raw.items():
        number = _num(value)
        if number is not None:
            urgencies[str(key)] = number
    drive = state.get("drive") if isinstance(state.get("drive"), dict) else {}
    if not drive and isinstance(state.get("drives"), dict):
        drive = state.get("drives")
    open_raw = drive.get("open_commitments")
    if not isinstance(open_raw, list):
        open_raw = [c for c in (drive.get("commitments") or [])
                    if isinstance(c, dict) and c.get("status") == "open"]
    commitments = []
    for item in open_raw[:20]:
        if not isinstance(item, dict):
            continue
        commitments.append({
            "id": item.get("id"),
            "drive": item.get("drive"),
            "need": item.get("need"),
            "summary": str(item.get("summary") or item.get("action") or "")[:240],
            "due": _num(item.get("due") or 0.0, 2),
            "created_at": _num(item.get("created_at"), 2),
        })
    pending_raw = drive.get("pending")
    pending = None
    if isinstance(pending_raw, dict):
        pending = {
            "id": pending_raw.get("id"),
            "drive": pending_raw.get("drive"),
            "action": str(pending_raw.get("action") or "")[:160],
            "urgency": _num(pending_raw.get("urgency")),
            "created_at": _num(pending_raw.get("created_at"), 2),
        }
    purpose_raw = state.get("purpose") if isinstance(state.get("purpose"), dict) else {}
    purpose = {key: purpose_raw.get(key) for key in ("top", "top_drive", "quiet")
               if key in purpose_raw}
    goals = {
        "dominant": psi.get("dominant") or core.get("dominant") or state.get("dominant"),
        "needs": needs,
        "urgencies": urgencies,
        "pending": pending,
        "open_commitments": commitments,
        "purpose": purpose,
    }

    body_raw = body if isinstance(body, dict) else (
        state.get("body") if isinstance(state.get("body"), dict) else {}
    )
    neuro = body_raw.get("neuro") if isinstance(body_raw.get("neuro"), dict) else {}
    body_out = {
        "attached": bool(body_raw),
        "capabilities": body_raw.get("capabilities"),
        "wiring_count": body_raw.get("wiring_count"),
        "success_rate": _num(body_raw.get("success_rate"), 3),
        "actions": neuro.get("proprioception"),
    }

    self_view = state.get("self_view") if isinstance(state.get("self_view"), dict) else {}
    self_model = state.get("self_model") if isinstance(state.get("self_model"), dict) else {}
    values_raw = values if values is not None else self_view.get("values")
    values_out: Any = []
    if isinstance(values_raw, list):
        for item in values_raw[:12]:
            if isinstance(item, dict):
                values_out.append({"id": item.get("id"), "weight": _num(item.get("weight"), 2)})
            else:
                values_out.append(str(item)[:80])
    elif isinstance(values_raw, dict):
        values_out = {str(key): _num(value.get("weight") if isinstance(value, dict) else value, 2)
                      for key, value in list(values_raw.items())[:12]}
    kernels_out: Dict[str, Any] = {}
    if isinstance(kernels, dict):
        for key in ("wired", "total", "loop_ok", "loop_total"):
            if key in kernels:
                kernels_out[key] = kernels.get(key)
    constraints = {
        "authority": "dsh-host",  # LAAP proposes; the host authorizes execution
        "values": values_out,
        "value_violations": _count(self_view.get("value_violations")),
        "control_boundary": sorted(str(x) for x in (self_model.get("control_boundary") or [])[:20]),
        "kernels": kernels_out,
    }
    return {
        "schema": SCHEMA,
        "identity": identity,
        "memory": memory,
        "world": world,
        "goals": goals,
        "body": body_out,
        "constraints": constraints,
    }


def validate_contract(obj: Any) -> List[str]:
    """Return a list of schema problems; an empty list means the contract is valid."""
    errors: List[str] = []
    if not isinstance(obj, dict):
        return ["contract must be an object"]
    if obj.get("schema") != SCHEMA:
        errors.append("unsupported schema")
    for segment in SEGMENTS:
        if not isinstance(obj.get(segment), dict):
            errors.append(f"missing segment: {segment}")
    if errors:
        return errors
    identity = obj["identity"]
    if not isinstance(identity.get("agent"), str) or not identity["agent"].strip():
        errors.append("identity.agent missing")
    memory = obj["memory"]
    for key in ("episodic", "facts", "skills"):
        if not isinstance(memory.get(key), int) or memory[key] < 0:
            errors.append(f"memory.{key} invalid")
    needs = obj["goals"].get("needs") or {}
    if not isinstance(needs, dict):
        errors.append("goals.needs invalid")
    else:
        for key, value in needs.items():
            if not isinstance(value, (int, float)) or not 0.0 <= float(value) <= 1.0:
                errors.append(f"need out of range: {key}")
    for item in obj["goals"].get("open_commitments") or []:
        if not isinstance(item, dict) or not item.get("id"):
            errors.append("commitment missing id")
    if not isinstance(obj["constraints"], dict):
        errors.append("constraints invalid")
    return errors


def _load_last_entry(ledger_path: Path) -> Optional[Dict[str, Any]]:
    if not ledger_path.exists():
        return None
    try:
        lines = [line for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if lines:
            entry = json.loads(lines[-1])
            if isinstance(entry, dict):
                return entry
    except Exception:  # noqa: BLE001
        return None
    return None


def _write_latest(path: Path, contract: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(canonical_json(contract), encoding="utf-8")
    os.replace(tmp, path)


def verify_files(ledger_path: Path, latest_path: Path) -> Dict[str, Any]:
    """Verify the hash chain and that the latest contract matches the chain tail."""
    errors: List[str] = []
    seq = 0
    prev = ""
    last_digest = ""
    if ledger_path.exists():
        try:
            lines = ledger_path.read_text(encoding="utf-8").splitlines()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "entries": 0, "last_digest": "", "latest_digest": None,
                    "errors": [repr(exc)]}
        for lineno, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except Exception:  # noqa: BLE001
                errors.append(f"line {lineno}: invalid json")
                break
            if not isinstance(entry, dict):
                errors.append(f"line {lineno}: entry is not an object")
                break
            if entry.get("seq") != seq + 1:
                errors.append(f"line {lineno}: seq mismatch")
            if entry.get("prev") != prev:
                errors.append(f"line {lineno}: prev digest mismatch")
            value = entry.get("digest")
            if not isinstance(value, str) or len(value) != 64:
                errors.append(f"line {lineno}: invalid digest")
            seq = int(entry.get("seq") or seq + 1)
            prev = str(value or "")
            last_digest = prev
    latest_digest: Optional[str] = None
    if latest_path.exists():
        try:
            latest_digest = digest(json.loads(latest_path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            errors.append("latest contract is unreadable")
    if last_digest != (latest_digest or ""):
        errors.append("latest contract does not match ledger tail")
    return {"ok": not errors, "entries": seq, "last_digest": last_digest,
            "latest_digest": latest_digest, "errors": errors[:20]}


class TransitionLog:
    """Append-only hash chain of state-contract digests + latest contract snapshot."""

    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "state"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.ledger = self.dir / "transitions.jsonl"
        self.latest = self.dir / "contract.json"
        self.seq = 0
        self.last_digest = ""
        entry = _load_last_entry(self.ledger)
        if entry:
            self.seq = int(entry.get("seq") or 0)
            self.last_digest = str(entry.get("digest") or "")

    def append(self, contract: Dict[str, Any], kind: str = "save",
               at: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """Append a transition when the contract digest changed; return the entry."""
        errors = validate_contract(contract)
        if errors:
            raise ValueError("invalid contract: " + "; ".join(errors))
        value = digest(contract)
        if value == self.last_digest:
            return None
        self.seq += 1
        entry = {
            "seq": self.seq,
            "at": round(float(at if at is not None else time.time()), 3),
            "kind": str(kind or "save")[:64],
            "prev": self.last_digest,
            "digest": value,
            "schema": contract.get("schema"),
        }
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")) + "\n"
        with self.ledger.open("a", encoding="utf-8") as fh:
            fh.write(line)
        _write_latest(self.latest, contract)
        self.last_digest = value
        return entry

    def verify(self) -> Dict[str, Any]:
        """Verify the whole chain and the latest snapshot without mutating anything."""
        return verify_files(self.ledger, self.latest)

    def latest_contract(self) -> Optional[Dict[str, Any]]:
        try:
            if self.latest.exists():
                obj = json.loads(self.latest.read_text(encoding="utf-8"))
                if not validate_contract(obj):
                    return obj
        except Exception:  # noqa: BLE001
            pass
        return None


def verify_state_dir(state_dir: Path) -> Dict[str, Any]:
    """Verify a state directory's contract ledger (read-only)."""
    base = Path(state_dir) / "state"
    return verify_files(base / "transitions.jsonl", base / "contract.json")
