"""Body Schema v2 — embodied self with multiple bodies, senses and agency.

Extends the existing capability-health BodySchema with an explicit body graph:
bodies, sensors, effectors, nerves, exteroception/interoception/proprioception/
nociception, efference-copy expectations and agency (did my action match my
prediction?). It is deliberately a model-independent bookkeeping layer: bodies
report real events; identity/relationship never depend on body availability.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = "laap.body.v2"
SIGNAL_KINDS = ("exteroception", "interoception", "proprioception", "nociception")


def _clamp(value: Any, low: float = 0.0, high: float = 1.0) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return low


class BodySchemaV2:
    def __init__(self, path: Path, *, root_body: str = "dsh",
                 body_schema: Any = None):
        self.path = Path(path)
        self.root_body = str(root_body or "dsh")
        self.error = ""
        self.data: Dict[str, Any] = {
            "schema": SCHEMA, "root_body": self.root_body,
            "bodies": {}, "nerves": {},
            "signals": {kind: [] for kind in SIGNAL_KINDS},
            "pending": {}, "actions": [],
            "agency": {"actions": 0, "matches": 0, "sum_error": 0.0,
                       "mean_error": 0.0, "rate": 0.0, "last": None},
            "nociception_total": 0.0, "updated_at": round(time.time(), 3),
        }
        self._load()
        self._ensure_root(body_schema)

    # ── persistence ────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return
        if not isinstance(loaded, dict) or loaded.get("schema") != SCHEMA:
            self.error = "unsupported body schema v2"
            return
        for key in ("bodies", "nerves", "signals", "pending", "actions", "agency"):
            if key in loaded:
                self.data[key] = loaded[key]
        if isinstance(self.data.get("bodies"), list):
            self.data["bodies"] = {}
        self.data["root_body"] = loaded.get("root_body") or self.root_body
        self.data["nociception_total"] = float(loaded.get("nociception_total") or 0.0)
        for kind in SIGNAL_KINDS:
            self.data.setdefault("signals", {}).setdefault(kind, [])

    def _save(self) -> None:
        self.data["updated_at"] = round(time.time(), 3)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    # ── bodies and nerves ──────────────────────────────────────────────
    def _touch_nerve(self, name: str, detail: str = "") -> None:
        nerve = self.data["nerves"].get(name)
        if isinstance(nerve, dict):
            nerve["activity"] = int(nerve.get("activity") or 0) + 1
            nerve["last_at"] = round(time.time(), 3)
            if detail:
                nerve["last_detail"] = str(detail)[:120]

    def _ensure_root(self, body_schema: Any = None) -> None:
        changed = False
        bodies = self.data["bodies"]
        if self.root_body not in bodies:
            bodies[self.root_body] = {
                "id": self.root_body, "platform": "dsh-harness", "role": "root",
                "online": True, "registered_at": round(time.time(), 3),
                "capabilities": [], "sensors": ["text", "tool_result", "clock"],
                "effectors": ["tool.*"], "permissions": {"scope": "host-mediated"},
                "risk": "host-authorized",
            }
            changed = True
        capabilities: List[str] = []
        wiring: List[Dict[str, Any]] = []
        if body_schema is not None:
            try:
                capabilities = [str(x) for x in (body_schema.capability_ids() or [])]
            except Exception:  # noqa: BLE001
                capabilities = []
            try:
                wiring = list(body_schema.wiring() or [])
            except Exception:  # noqa: BLE001
                wiring = []
        root = bodies[self.root_body]
        if capabilities:
            merged = sorted(set(root.get("capabilities") or []) | set(capabilities))
            if merged != sorted(root.get("capabilities") or []):
                root["capabilities"] = merged
                changed = True
        for item in wiring:
            if not isinstance(item, dict):
                continue
            name = str(item.get("signal") or "")[:60]
            if not name:
                continue
            if name not in self.data["nerves"]:
                self.data["nerves"][name] = {
                    "signal": name, "producer": str(item.get("producer") or "")[:80],
                    "consumer": str(item.get("consumer") or "")[:80],
                    "latency": str(item.get("latency") or "")[:30],
                    "arc": str(item.get("arc") or "")[:30],
                    "capability": str(item.get("capability") or "")[:60],
                    "activity": 0, "last_at": 0.0, "status": "declared",
                }
                changed = True
        # v2 intrinsic nerves
        for name, producer, consumer, arc in (
            ("efference.copy", "planning", "action", "predictive"),
            ("action.echo", "action", "proprioception/agency", "predictive"),
            ("nociception", "action.error", "recovery/PSI", "reflex"),
            ("interoception", "PSI/energy", "planner", "modulatory"),
        ):
            if name not in self.data["nerves"]:
                self.data["nerves"][name] = {
                    "signal": name, "producer": producer, "consumer": consumer,
                    "latency": "每步", "arc": arc, "capability": "",
                    "activity": 0, "last_at": 0.0, "status": "declared",
                }
                changed = True
        if changed:
            self._save()

    def sync_root_capabilities(self, capability_ids: List[str],
                               wiring: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Update root body capabilities/nerves from the legacy BodySchema."""
        changed = False
        bodies = self.data["bodies"]
        if self.root_body not in bodies:
            self._ensure_root(None)
        root = bodies[self.root_body]
        merged = sorted(set(root.get("capabilities") or []) | set(capability_ids or []))
        if merged != sorted(root.get("capabilities") or []):
            root["capabilities"] = merged
            changed = True
        for item in wiring or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("signal") or "")[:60]
            if name and name not in self.data["nerves"]:
                self.data["nerves"][name] = {
                    "signal": name, "producer": str(item.get("producer") or "")[:80],
                    "consumer": str(item.get("consumer") or "")[:80],
                    "latency": str(item.get("latency") or "")[:30],
                    "arc": str(item.get("arc") or "")[:30],
                    "capability": str(item.get("capability") or "")[:60],
                    "activity": 0, "last_at": 0.0, "status": "declared",
                }
                changed = True
        if changed:
            self._save()
        return self.summary()

    def register_body(self, body_id: str, platform: str, *, capabilities: Optional[List[str]] = None,
                      sensors: Optional[List[str]] = None, effectors: Optional[List[str]] = None,
                      permissions: Optional[Dict[str, Any]] = None,
                      risk: str = "host-authorized", online: bool = True) -> Dict[str, Any]:
        body_id = str(body_id or "").strip()[:60]
        if not body_id:
            raise ValueError("body_id is required")
        body = self.data["bodies"].get(body_id) or {"id": body_id, "registered_at": round(time.time(), 3)}
        body.update({
            "platform": str(platform or "unknown")[:60],
            "role": "root" if body_id == self.root_body else "attached",
            "online": bool(online),
            "capabilities": sorted({str(x) for x in (capabilities or body.get("capabilities") or [])}),
            "sensors": sorted({str(x) for x in (sensors or body.get("sensors") or [])}),
            "effectors": sorted({str(x) for x in (effectors or body.get("effectors") or [])}),
            "permissions": permissions if isinstance(permissions, dict) else (body.get("permissions") or {}),
            "risk": str(risk or "host-authorized")[:40],
        })
        self.data["bodies"][body_id] = body
        self._save()
        return {"ok": True, "body": body}

    # ── senses ─────────────────────────────────────────────────────────
    def record_signal(self, kind: str, intensity: float = 0.5, *, source: str = "",
                      body_id: str = "dsh", note: str = "") -> Dict[str, Any]:
        kind = str(kind or "").strip().lower()
        if kind not in SIGNAL_KINDS:
            raise ValueError(f"unknown signal kind: {kind}")
        entry = {"ts": round(time.time(), 3), "kind": kind, "intensity": round(_clamp(intensity), 3),
                 "source": str(source or body_id)[:60], "body_id": str(body_id or "dsh")[:60],
                 "note": str(note or "")[:120]}
        signals = self.data["signals"].setdefault(kind, [])
        signals.append(entry)
        self.data["signals"][kind] = signals[-100:]
        if kind == "nociception":
            self.data["nociception_total"] = round(
                float(self.data.get("nociception_total") or 0.0) + entry["intensity"], 3)
            self._touch_nerve("nociception", entry["note"])
        elif kind == "interoception":
            self._touch_nerve("interoception", entry["note"])
        elif kind == "proprioception":
            self._touch_nerve("action.echo", entry["note"])
        elif kind == "exteroception":
            self._touch_nerve("user.message", entry["note"])
        self._save()
        return entry

    # ── action / efference copy / agency ───────────────────────────────
    def begin_action(self, effector: str, *, body_id: str = "dsh",
                     expected_success: float = 0.6, summary: str = "") -> Dict[str, Any]:
        now = time.time()
        action_id = f"act-{int(now * 1000)}-{len(self.data.get('pending') or {})}"
        token = {
            "action_id": action_id, "effector": str(effector or "tool")[:80],
            "body_id": str(body_id or "dsh")[:60],
            "expected_success": round(_clamp(expected_success), 3),
            "summary": str(summary or "")[:160], "started_at": round(now, 3),
        }
        pending = self.data.setdefault("pending", {})
        pending[action_id] = token
        # Bound stale pending actions; they are not silently "successful".
        if len(pending) > 50:
            oldest = sorted(pending.values(), key=lambda item: item.get("started_at") or 0)[:len(pending) - 50]
            for item in oldest:
                pending.pop(item.get("action_id"), None)
        self._touch_nerve("efference.copy", token["effector"])
        self._save()
        return dict(token)

    def finish_action(self, action_id: str, *, success: bool,
                      error: str = "", observed_success: Optional[float] = None,
                      note: str = "") -> Dict[str, Any]:
        pending = self.data.setdefault("pending", {})
        token = pending.pop(action_id, None)
        if not isinstance(token, dict):
            now = time.time()
            token = {"action_id": action_id, "effector": "unknown", "expected_success": 0.5,
                     "started_at": round(now, 3), "summary": ""}
        actual = float(observed_success) if observed_success is not None else (1.0 if success else 0.0)
        actual = _clamp(actual)
        expected = _clamp(token.get("expected_success"), 0.0, 1.0)
        error_magnitude = round(abs(expected - actual), 3)
        agency = round(max(0.0, 1.0 - error_magnitude), 3)
        matched = error_magnitude <= 0.35
        agent = self.data.setdefault("agency", {})
        agent["actions"] = int(agent.get("actions") or 0) + 1
        if matched:
            agent["matches"] = int(agent.get("matches") or 0) + 1
        agent["sum_error"] = round(float(agent.get("sum_error") or 0.0) + error_magnitude, 3)
        agent["mean_error"] = round(agent["sum_error"] / max(1, agent["actions"]), 3)
        agent["rate"] = round(int(agent.get("matches") or 0) / max(1, agent["actions"]), 3)
        agent["last"] = {"action_id": action_id, "agency": agency,
                         "expected_success": expected, "actual_success": actual,
                         "at": round(time.time(), 3)}
        record = {
            "action_id": action_id, "effector": token.get("effector"),
            "body_id": token.get("body_id") or "dsh",
            "started_at": token.get("started_at"), "finished_at": round(time.time(), 3),
            "expected_success": expected, "actual_success": actual,
            "expectation_error": error_magnitude, "agency": agency,
            "matched": matched, "success": bool(success), "error": str(error or "")[:160],
            "note": str(note or "")[:120],
        }
        actions = self.data.setdefault("actions", [])
        actions.append(record)
        self.data["actions"] = actions[-200:]
        proprio = self._make_signal("proprioception", actual, source=record["effector"],
                                    body_id=record["body_id"],
                                    note="action " + ("ok" if success else "fail"))
        self.data["signals"]["proprioception"] = (
            self.data["signals"].get("proprioception", []) + [proprio])[-100:]
        self._touch_nerve("action.echo", str(record["effector"]))
        nociception = None
        if not success or actual < 0.5:
            nociception = self._make_signal(
                "nociception", 0.55 + 0.35 * (1.0 - actual),
                source=record["effector"], body_id=record["body_id"],
                note=str(error or note or "action failed")[:120],
            )
            self.data["signals"]["nociception"] = (
                self.data["signals"].get("nociception", []) + [nociception])[-100:]
            self.data["nociception_total"] = round(
                float(self.data.get("nociception_total") or 0.0) + nociception["intensity"], 3)
            self._touch_nerve("nociception", nociception["note"])
        self._save()
        return {"ok": True, "action_id": action_id, "agency": agency,
                "expectation_error": error_magnitude, "matched": matched,
                "expected_success": expected, "actual_success": actual,
                "nociception": nociception, "success": bool(success)}

    @staticmethod
    def _make_signal(kind: str, intensity: float, *, source: str, body_id: str,
                     note: str) -> Dict[str, Any]:
        return {"ts": round(time.time(), 3), "kind": kind,
                "intensity": round(_clamp(intensity), 3), "source": str(source or "")[:60],
                "body_id": str(body_id or "dsh")[:60], "note": str(note or "")[:120]}

    # ── summary ────────────────────────────────────────────────────────
    def summary(self) -> Dict[str, Any]:
        data = self.data
        bodies = data.get("bodies") or {}
        signals = data.get("signals") or {}
        agency = data.get("agency") or {}
        last_action = (data.get("actions") or [None])[-1]
        signal_counts = {kind: len(signals.get(kind) or []) for kind in SIGNAL_KINDS}
        nociception_recent = (signals.get("nociception") or [])[-3:]
        line = (
            f"身体图式 v2：{len(bodies)} 个身体、{len(data.get('nerves') or {})} 条神经；"
            f"能动感匹配率 {float(agency.get('rate') or 0.0):.2f}"
            f"（{int(agency.get('actions') or 0)} 次动作，平均预期误差 {float(agency.get('mean_error') or 0.0):.2f}）；"
            f"伤害感受累计 {float(data.get('nociception_total') or 0.0):.2f}"
        )
        return {
            "available": True, "schema": SCHEMA, "root_body": self.root_body,
            "bodies": len(bodies),
            "body_list": [
                {"id": bid, "platform": body.get("platform"), "online": body.get("online"),
                 "capabilities": len(body.get("capabilities") or [])}
                for bid, body in bodies.items()
            ],
            "capabilities": sum(len(body.get("capabilities") or []) for body in bodies.values()),
            "nerves": len(data.get("nerves") or {}),
            "nerves_active": sum(1 for nerve in (data.get("nerves") or {}).values()
                                 if isinstance(nerve, dict) and int(nerve.get("activity") or 0) > 0),
            "signals": signal_counts,
            "nociception_total": float(data.get("nociception_total") or 0.0),
            "nociception_recent": nociception_recent,
            "agency": dict(agency),
            "last_action": last_action,
            "error": self.error, "line": line,
        }
