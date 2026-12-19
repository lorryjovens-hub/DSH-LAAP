"""Cognitive Dynamics Engine v1 (`laap.dynamics.v1`).

A small, inspectable realization of the consciousness-dynamics loop that
combines established frameworks rather than claiming biological realism:

* **Global workspace** (Baars; Dehaene & Changeux): limited-capacity attention
  selects a few candidates, then broadcasts them.
* **Predictive processing** (Clark; Friston): prediction error and precision
  modulate salience; surprising/uncertain signals are prioritized.
* **Core affect and appraisal** (Russell; Barrett; Scherer): need deficits,
  valence/arousal and interoception/nociception weight attention.
* **Neurodynamics**: recurrent softmax with lateral inhibition and
  winner-take-all amplification (an attractor-like settling), plus
  neuromodulatory *gains* as interpretable scalar analogs (norepinephrine =
  alerting/salience, dopamine = approach/exploration, serotonin = caution,
  oxytocin = social salience), never chemical claims.

The output of a cycle is: selected broadcast items, attention focus, gain
vector, a suggested mode, confidence/uncertainty, and an explicit trace of the
inputs. It is not an autopilot: suggestions are records until a later phase
adopts them as control inputs.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from laap_redact import redact_sensitive

SCHEMA = "laap.dynamics.v1"
WORKSPACE_CAPACITY = 4  # limited capacity (Cowan's ~4); configurable per cycle


def _clamp(value: Any, low: float = 0.0, high: float = 1.0) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return low


def neuromodulatory_gains(*, need_deficits: Optional[Dict[str, Any]] = None,
                          arousal: float = 0.5, valence: float = 0.0,
                          nociception: float = 0.0,
                          prediction_error: float = 0.0) -> Dict[str, Any]:
    """Interpretable scalar “neuromodulator” analogs from body/need signals."""
    deficits = {str(k): _clamp(v) for k, v in (need_deficits or {}).items()}
    max_deficit = max(deficits.values(), default=0.0)
    growth = deficits.get("growth", 0.0)
    autonomy = deficits.get("autonomy", 0.0)
    relatedness = deficits.get("relatedness", 0.0)
    aph = _clamp(arousal)
    val = _clamp(valence, -1.0, 1.0)
    noc = _clamp(nociception)
    pe = _clamp(prediction_error)
    norepinephrine = _clamp(0.75 + 0.45 * max_deficit + 0.40 * aph + 0.45 * noc + 0.35 * pe,
                            0.5, 2.0)
    dopamine = _clamp(0.75 + 0.45 * max(growth, autonomy) + 0.30 * max(0.0, val) + 0.25 * pe,
                      0.5, 2.0)
    serotonin = _clamp(0.80 + 0.65 * noc + 0.35 * max(0.0, -val) + 0.25 * (1.0 - aph),
                       0.5, 2.0)
    oxytocin = _clamp(0.75 + 0.55 * relatedness + 0.25 * max(0.0, val), 0.5, 2.0)
    return {
        "norepinephrine": round(norepinephrine, 3),
        "dopamine": round(dopamine, 3),
        "serotonin": round(serotonin, 3),
        "oxytocin": round(oxytocin, 3),
        "inputs": {"need_deficits": deficits, "arousal": round(aph, 3),
                   "valence": round(val, 3), "nociception": round(noc, 3),
                   "prediction_error": round(pe, 3)},
        "note": "interpretable engineering gains; not chemical claims",
    }


def _kind_gain(kind: str, gains: Dict[str, Any]) -> float:
    ne = float(gains.get("norepinephrine") or 1.0)
    da = float(gains.get("dopamine") or 1.0)
    se = float(gains.get("serotonin") or 1.0)
    ox = float(gains.get("oxytocin") or 1.0)
    if kind in ("perception", "need"):
        return ne
    if kind in ("memory", "intention"):
        return 0.5 * da + 0.5 * ne
    if kind == "commitment":
        return 0.5 * se + 0.5 * da
    if kind in ("body",):
        return 0.5 * ne + 0.5 * se
    if kind in ("relationship", "social"):
        return ox
    return 0.5 * ne + 0.5 * da


def metacognitive_gate(decision: Dict[str, Any],
                       last_cycle: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Let the latest attention cycle downgrade 'allow' to 'verify_first'."""
    out = dict(decision or {})
    reasons: List[str] = []
    if isinstance(last_cycle, dict):
        if last_cycle.get("mode") == "recover_or_verify":
            reasons.append("注意在恢复/核验模式")
        if last_cycle.get("uncertain"):
            reasons.append("最近一轮注意/记忆置信不足")
        try:
            confidence = float(last_cycle.get("confidence") or 0.0)
            if 0.0 < confidence < 0.35:
                reasons.append("注意置信度低于 0.35")
        except (TypeError, ValueError):
            pass
    if reasons:
        out["metacognitive"] = {"reasons": reasons, "original": out.get("decision"),
                                "downgraded": False}
        if out.get("decision") == "allow":
            out["decision"] = "verify_first"
            out["because"] = ((out.get("because") or "")
                              + "；元认知门：" + "；".join(reasons) + "，先小步验证")
            out["metacognitive"]["downgraded"] = True
    return out


def _softmax(values: List[float], temperature: float = 0.7) -> List[float]:
    if not values:
        return []
    t = max(0.05, float(temperature))
    top = max(values)
    exps = [math.exp((value - top) / t) for value in values]
    total = sum(exps)
    if total <= 0 or not math.isfinite(total):
        return [1.0 / len(values)] * len(values)
    return [value / total for value in exps]


def compete(candidates: List[Dict[str, Any]], gains: Dict[str, Any], *,
            capacity: int = WORKSPACE_CAPACITY, steps: int = 4,
            temperature: float = 0.7, inhibition: float = 0.35) -> List[Dict[str, Any]]:
    """Winner-take-all-like attractor settling over candidates (bounded)."""
    clean: List[Dict[str, Any]] = []
    seen = set()
    for item in candidates or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        key = str(item.get("id") or text)
        if not text or key in seen:
            continue
        seen.add(key)
        base = _clamp(item.get("base"), 0.0, 1.0)
        verified = bool(item.get("verified"))
        trust_bonus = 0.12 if verified else 0.0
        priority = base * _kind_gain(str(item.get("kind") or "perception"), gains) + trust_bonus
        clean.append({**item, "text": text, "priority": round(priority, 4)})
    if not clean:
        return []
    max_priority = max(item["priority"] for item in clean) or 1.0
    weights = [item["priority"] / max_priority for item in clean]
    attention = _softmax(weights, temperature)
    for _ in range(max(0, int(steps))):
        # Winner-take-all amplification plus global inhibition (bounded).
        amplified = []
        for weight, prob in zip(weights, attention):
            value = weight * (0.65 + 0.55 * prob * len(weights) - inhibition)
            amplified.append(max(0.01, min(4.0, value)))
        weights = amplified
        attention = _softmax(weights, temperature)
    ranked = sorted(zip(clean, attention), key=lambda pair: (-pair[1], -pair[0]["base"]))
    broadcast = []
    for item, attention_weight in ranked[:max(1, min(12, int(capacity or WORKSPACE_CAPACITY)))]:
        broadcast.append({
            "id": item.get("id"), "kind": item.get("kind") or "perception",
            "text": item["text"][:240], "why": item.get("why") or "",
            "base": round(float(item.get("base") or 0.0), 3),
            "priority": item["priority"], "attention": round(float(attention_weight), 4),
            "verified": bool(item.get("verified")), "source": str(item.get("source") or ""),
        })
    return broadcast


class DynamicsEngine:
    """Persistent attention/global-workspace cycle with audit history."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.error = ""
        self.cycle_count = 0
        self.history: List[Dict[str, Any]] = []
        self.last_cycle: Optional[Dict[str, Any]] = None
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return
        if not isinstance(loaded, dict) or loaded.get("schema") != SCHEMA:
            self.error = "unsupported dynamics schema"
            return
        self.cycle_count = int(loaded.get("cycle_count") or 0)
        self.history = [x for x in (loaded.get("history") or []) if isinstance(x, dict)][-20:]
        self.last_cycle = loaded.get("last_cycle") if isinstance(loaded.get("last_cycle"), dict) else None

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"schema": SCHEMA, "updated": round(time.time(), 3),
                       "cycle_count": self.cycle_count,
                       "history": self.history[-20:], "last_cycle": self.last_cycle}
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    def cycle(self, *, text: str = "", role: str = "user", salience: float = 0.5,
              need_deficits: Optional[Dict[str, Any]] = None,
              affect: Optional[Dict[str, Any]] = None,
              memory_items: Optional[List[Dict[str, Any]]] = None,
              workspace_candidates: Optional[List[Dict[str, Any]]] = None,
              body: Optional[Dict[str, Any]] = None,
              prediction_error: float = 0.0, now: Optional[float] = None,
              capacity: int = WORKSPACE_CAPACITY) -> Dict[str, Any]:
        now = float(now if now is not None else time.time())
        affect = affect if isinstance(affect, dict) else {}
        valence = _clamp(affect.get("valence"), -1.0, 1.0)
        arousal = _clamp(affect.get("arousal", 0.5))
        nociception = 0.0
        if isinstance(body, dict):
            recent = body.get("nociception_recent")
            if isinstance(recent, list) and recent:
                last = recent[-1] if isinstance(recent[-1], dict) else {}
                nociception = _clamp(last.get("intensity"))
        gains = neuromodulatory_gains(need_deficits=need_deficits, arousal=arousal,
                                      valence=valence, nociception=nociception,
                                      prediction_error=prediction_error)
        candidates: List[Dict[str, Any]] = []
        if text and role == "user":
            candidates.append({
                "id": "perception:current", "kind": "perception",
                "text": f"用户在说：{redact_sensitive(str(text))[:120]}",
                "base": round(_clamp(0.45 + 0.45 * salience), 3),
                "why": "当前感知", "source": "user",
            })
        for item in workspace_candidates or []:
            if not isinstance(item, dict):
                continue
            candidates.append({
                "id": str(item.get("id") or ""), "kind": str(item.get("kind") or "need"),
                "text": redact_sensitive(item.get("text") or ""), "base": _clamp(item.get("base")),
                "why": str(item.get("why") or ""), "source": "workspace",
            })
        for item in memory_items or []:
            if not isinstance(item, dict):
                continue
            text_i = redact_sensitive(item.get("text") or "")
            if not text_i:
                continue
            candidates.append({
                "id": f"memory:{item.get('node_id') or text_i[:16]}", "kind": "memory",
                "text": text_i[:200], "base": _clamp(item.get("score")),
                "why": "记忆场激活", "verified": bool(item.get("verified")),
                "source": str(item.get("source") or ""),
            })
        if isinstance(body, dict) and nociception > 0:
            candidates.append({
                "id": "body:nociception", "kind": "body",
                "text": f"身体伤害感受（强度 {nociception:.2f}）",
                "base": round(_clamp(0.55 + 0.35 * nociception), 3),
                "why": "失败/疼痛信号", "source": "body",
            })
        broadcast = compete(candidates, gains, capacity=capacity)
        focus = broadcast[0] if broadcast else None
        top_kind = str(focus.get("kind") or "") if focus else ""
        if top_kind == "body":
            mode = "recover_or_verify"
            suggestion = "先停下检查失败/伤害，走恢复预案；不要硬上"
        elif top_kind in ("commitment", "intention"):
            mode = "follow_through"
            suggestion = "跟进未完成承诺/意图，但先确认时机与授权"
        elif top_kind == "memory":
            mode = "recall_grounded"
            suggestion = "把浮现记忆当线索；不确定就声明或追问"
        elif top_kind == "need":
            mode = "need_directed"
            suggestion = f"当前主导注意在需求：{focus.get('text') if focus else ''}；可主动但别变成播报"
        else:
            mode = "respond"
            suggestion = "先给判断再展开；不确定就核实"
        confidence = round(float(focus.get("attention") or 0.0), 3) if focus else 0.0
        uncertain = bool(confidence < 0.35 or not focus)
        self.cycle_count += 1
        cycle = {
            "cycle_id": f"cy-{int(now * 1000)}-{self.cycle_count}",
            "ts": round(now, 3), "role": role,
            "focus": focus,
            "broadcast": broadcast,
            "mode": mode, "suggestion": suggestion,
            "confidence": confidence, "uncertain": uncertain,
            "gains": gains,
            "inputs": {"text": redact_sensitive(text)[:120], "role": role,
                       "need_deficits": gains["inputs"]["need_deficits"],
                       "affect": {"valence": round(valence, 3), "arousal": round(arousal, 3)},
                       "memory_candidates": len(memory_items or []),
                       "workspace_candidates": len(workspace_candidates or []),
                       "nociception": round(nociception, 3)},
        }
        cycle["summary"] = (
            f"注意：{(focus or {}).get('text', '无')[:60]}；模式 {mode}；"
            f"置信 {confidence}；广播 {len(broadcast)} 项"
        )
        self.history = (self.history + [cycle])[-20:]
        self.last_cycle = cycle
        self._save()
        return cycle

    def summary(self) -> Dict[str, Any]:
        cycle = self.last_cycle or {}
        focus = cycle.get("focus") or {}
        broadcast = cycle.get("broadcast") or []
        memory_snippets = [item for item in broadcast if item.get("kind") == "memory"][:2]
        line = ""
        if cycle:
            line = (f"注意 {(focus.get('text') or '—')[:60]}；模式 {cycle.get('mode')}；"
                    f"置信 {cycle.get('confidence')}；浮现记忆 {len(memory_snippets)} 条")
        return {
            "available": True, "schema": SCHEMA, "cycle_count": self.cycle_count,
            "last_cycle": {
                "cycle_id": cycle.get("cycle_id"), "ts": cycle.get("ts"),
                "mode": cycle.get("mode"), "confidence": cycle.get("confidence"),
                "uncertain": cycle.get("uncertain"), "suggestion": cycle.get("suggestion"),
                "focus": focus, "gains": cycle.get("gains"),
                "broadcast": broadcast[:4],
                "memory_snippets": [item.get("text") for item in memory_snippets],
                "summary": cycle.get("summary"),
            } if cycle else None,
            "history_count": len(self.history),
            "line": line, "error": self.error,
        }
