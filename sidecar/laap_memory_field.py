"""LAAP Memory Field v1 — associative activation instead of top-k retrieval.

This is a deliberately small, explainable prototype of memory as a dynamic
process rather than a static store:

* encoding gate — only surprising / need-relevant / verified / consequential
  traces enter the field strongly (the raw stores remain untouched);
* trace graph — nodes carry source, confidence, valence, need tags and time;
  edges are associative (lexical co-occurrence) and Hebbian (co-recall);
* spreading activation — a cue (plus current need deficits) seeds the field and
  activation propagates over edges with decay and global inhibition, so
  associated traces can surface without sharing a query token;
* reconsolidation — when traces are recalled, they are marked reconstructed,
  strengthened and linked to co-recalled traces;
* metamemory — recall returns an explicit confidence estimate and an
  ``uncertain`` flag instead of pretending every recall is equally reliable.

It is not a neural network and claims no consciousness: it is the smallest
runnable mechanism that makes the dynamic claims testable.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from laap_memory_quality import contains_junk_marker, is_junk_concept, text_hash, tokenize
from laap_redact import redact_sensitive

SCHEMA = "laap.memory_field.v1"
MAX_NODES = 400
MAX_EDGES_PER_NODE = 6
GATE_THRESHOLD = 0.42

NEED_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "autonomy": ("自己", "自主", "决定", "选择", "自由", "不想被安排", "拿主意"),
    "competence": ("成功", "做到", "修好", "能力", "技能", "擅长", "完成", "搞定"),
    "certainty": ("确定", "核实", "验证", "不确定", "风险", "正确", "错了", "检查", "确认"),
    "growth": ("学习", "学会", "进步", "改进", "升级", "成长", "优化", "修复"),
    "relatedness": ("一起", "朋友", "关系", "陪", "聊", "喜欢", "信任", "连接"),
}


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def need_tags_from_text(text: Any) -> Dict[str, float]:
    """Lightweight need-tagging of a trace from explicit lexical cues."""
    low = str(text or "").lower()
    tags: Dict[str, float] = {}
    for need, words in NEED_KEYWORDS.items():
        hits = sum(1 for word in words if word.lower() in low)
        if hits:
            tags[need] = round(min(1.0, 0.4 + 0.3 * hits), 3)
    return tags


def node_id(kind: str, text: str) -> str:
    return hashlib.sha1(f"{kind}:{text_hash(text)}".encode("utf-8")).hexdigest()[:16]


class MemoryField:
    """Persistent trace graph with spreading activation and a small encoding gate."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.edges: Dict[str, Dict[str, Any]] = {}
        self.gate_stats: Dict[str, int] = {"stored": 0, "skipped": 0}
        self.error = ""
        self.schema = SCHEMA
        self.recall_count = 0
        self._load()

    # ── persistence ────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            self.error = "unsupported memory field schema"
            return
        nodes = data.get("nodes")
        if isinstance(nodes, dict):
            self.nodes = {str(k): v for k, v in nodes.items()
                          if isinstance(v, dict) and isinstance(v.get("text"), str)}
        edges = data.get("edges")
        if isinstance(edges, list):
            for edge in edges:
                if not isinstance(edge, dict):
                    continue
                a, b = str(edge.get("a") or ""), str(edge.get("b") or "")
                if not a or not b or a == b or a not in self.nodes or b not in self.nodes:
                    continue
                key = "|".join(sorted((a, b)))
                self.edges[key] = {"a": a, "b": b,
                                   "weight": clamp(float(edge.get("weight") or 0.2), 0.01, 1.0),
                                   "kind": str(edge.get("kind") or "associative")}
        gate = data.get("gate_stats")
        if isinstance(gate, dict):
            self.gate_stats = {"stored": int(gate.get("stored") or 0),
                               "skipped": int(gate.get("skipped") or 0)}
        self.recall_count = int(data.get("recall_count") or 0)

    def _save(self) -> None:
        payload = {
            "schema": SCHEMA,
            "updated": round(time.time(), 3),
            "nodes": self.nodes,
            "edges": list(self.edges.values()),
            "gate_stats": self.gate_stats,
            "recall_count": self.recall_count,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    # ── encoding ───────────────────────────────────────────────────────
    @staticmethod
    def encoding_gate(*, surprise: float = 0.0, need_relevance: float = 0.0,
                      affect: float = 0.0, verified: bool = False,
                      commitment: bool = False) -> Dict[str, Any]:
        """Decide whether a trace deserves field encoding; weights are inspected."""
        components = {
            "surprise": round(0.35 * clamp(surprise), 4),
            "need": round(0.30 * clamp(need_relevance), 4),
            "affect": round(0.20 * clamp(affect), 4),
            "verified": round(0.10 * (1.0 if verified else 0.0), 4),
            "commitment": round(0.05 * (1.0 if commitment else 0.0), 4),
        }
        score = round(sum(components.values()), 4)
        return {"score": score, "store": score >= GATE_THRESHOLD,
                "threshold": GATE_THRESHOLD, "components": components}

    def _connect(self, new_id: str, new_tokens: set, *, max_neighbors: int = MAX_EDGES_PER_NODE) -> None:
        if not new_tokens:
            return
        scored: List[Tuple[float, str]] = []
        for other_id, other in self.nodes.items():
            if other_id == new_id:
                continue
            other_tokens = set(tokenize(other.get("text") or ""))
            if not other_tokens:
                continue
            common = len(new_tokens & other_tokens)
            if not common:
                continue
            overlap = common / max(1, min(len(new_tokens), len(other_tokens)))
            if overlap >= 0.18:
                scored.append((overlap, other_id))
        scored.sort(reverse=True)
        for overlap, other_id in scored[:max_neighbors]:
            key = "|".join(sorted((new_id, other_id)))
            previous = self.edges.get(key)
            weight = clamp(0.25 + 0.65 * overlap, 0.05, 1.0)
            if previous:
                previous["weight"] = clamp(max(previous["weight"], weight), 0.05, 1.0)
            else:
                self.edges[key] = {"a": new_id, "b": other_id, "weight": round(weight, 4),
                                   "kind": "associative"}

    def encode(self, kind: str, text: str, *, source: str = "self_inferred",
               verified: bool = False, confidence: float = 0.6, valence: float = 0.0,
               needs: Optional[Dict[str, float]] = None, ts: Optional[float] = None,
               origin: str = "", strength: float = 0.6, touch: bool = True,
               autosave: bool = True) -> Optional[Dict[str, Any]]:
        text = re.sub(r"\s+", " ", redact_sensitive(text)).strip()[:800]
        if len(text) < 3 or contains_junk_marker(text):
            return None
        kind = kind if kind in ("episode", "fact", "skill", "belief") else "episode"
        nid = node_id(kind, text)
        existing = self.nodes.get(nid)
        if existing is not None:
            if touch:
                existing["strength"] = round(min(1.0, float(existing.get("strength") or 0.6) + 0.03), 4)
                existing["last_active"] = round(time.time(), 3)
                existing["observations"] = int(existing.get("observations") or 1) + 1
                if source == "user_said" or (verified and not existing.get("verified")):
                    existing["source"] = source
                    existing["verified"] = bool(verified)
                    existing["confidence"] = max(float(existing.get("confidence") or 0.6),
                                                 clamp(confidence))
                if autosave:
                    self._save()
            return existing
        now = float(ts if ts is not None else time.time())
        node = {
            "id": nid, "kind": kind, "text": text,
            "source": str(source or "self_inferred"),
            "verified": bool(verified),
            "confidence": round(clamp(confidence), 3),
            "valence": round(float(valence or 0.0), 3),
            "needs": dict(needs or need_tags_from_text(text)),
            "ts": round(now, 3), "created_at": round(time.time(), 3),
            "last_active": round(time.time(), 3),
            "strength": round(clamp(strength), 3),
            "recall_count": 0, "reconstruction_count": 0,
            "observations": 1, "origin": str(origin or "")[:40],
        }
        self.nodes[nid] = node
        self._connect(nid, set(tokenize(text)))
        if len(self.nodes) > MAX_NODES:
            # Evict the weakest, least recently active non-verified traces first.
            ordered = sorted(self.nodes.values(), key=lambda item: (
                float(item.get("strength") or 0.5) * 0.6
                + (1.0 if item.get("verified") else 0.0) * 0.4
                + min(1.0, float(item.get("last_active") or 0) / max(1.0, time.time())) * 0.2
                + float(item.get("recall_count") or 0) * 0.01
            ))
            for victim in ordered[:max(1, len(self.nodes) - MAX_NODES)]:
                victim_id = victim["id"]
                self.nodes.pop(victim_id, None)
                for key in [k for k, edge in self.edges.items()
                            if victim_id in (edge.get("a"), edge.get("b"))]:
                    self.edges.pop(key, None)
        if autosave:
            self._save()
        return node

    def sync_sources(self, episodic: Any = None, semantic: Any = None,
                     procedural: Any = None) -> Dict[str, Any]:
        """Project existing restored stores into the field (idempotent, no touch)."""
        added = 0
        before = len(self.nodes)
        try:
            for trace in list(getattr(episodic, "episodes", []) or [])[-300:]:
                content = str(getattr(trace, "content", "") or "")
                if not content:
                    continue
                source = "user_said" if content.startswith("用户说：") else "self_inferred"
                self.encode(
                    "episode", content, source=source, confidence=float(getattr(trace, "confidence", 0.6) or 0.6),
                    valence=float(getattr(trace, "emotional_valence", 0.0) or 0.0),
                    ts=float(getattr(trace, "timestamp", 0.0) or time.time()),
                    origin="episodic", touch=False, autosave=False,
                )
        except Exception:  # noqa: BLE001
            pass
        try:
            for concept_id, concept in list((getattr(semantic, "concepts", {}) or {}).items())[-300:]:
                definition = str((concept or {}).get("definition") or "")
                if is_junk_concept(concept_id, definition):
                    continue
                self.encode("fact", f"{concept_id}：{definition}",
                            source="self_inferred", confidence=0.6,
                            origin="semantic", touch=False, autosave=False)
        except Exception:  # noqa: BLE001
            pass
        try:
            for skill_id, skill in list((getattr(procedural, "skills", {}) or {}).items())[-100:]:
                if not isinstance(skill, dict):
                    continue
                steps = " → ".join(str(step) for step in (skill.get("steps") or [])[:12])
                text = f"技能「{skill.get('name') or skill_id}」：{steps}"
                source = "tool_verified" if str(skill_id).startswith("tool:") else "self_inferred"
                self.encode("skill", text, source=source,
                            verified=str(skill_id).startswith("tool:"),
                            confidence=float(skill.get("proficiency") or 0.5),
                            origin="procedural", touch=False, autosave=False)
        except Exception:  # noqa: BLE001
            pass
        added = max(0, len(self.nodes) - before)
        if added:
            self._save()
        return {"added": added, "total_nodes": len(self.nodes), "total_edges": len(self.edges)}

    def observe_episode(self, text: str, *, source: str = "user_said",
                        valence: float = 0.0, surprise: float = 0.0,
                        need_relevance: float = 0.0, affect: float = 0.3,
                        verified: bool = False, commitment: bool = False,
                        needs: Optional[Dict[str, float]] = None,
                        ts: Optional[float] = None) -> Dict[str, Any]:
        """Apply the encoding gate to a new experience and persist the outcome."""
        gate = self.encoding_gate(surprise=surprise, need_relevance=need_relevance,
                                  affect=affect, verified=verified, commitment=commitment)
        text = str(text or "")
        if not text.startswith(("用户说：", "我做了：")):
            text = f"{'用户说' if source == 'user_said' else '我做了'}：{text[:500]}"
        if gate["store"]:
            node = self.encode("episode", text, source=source, verified=verified,
                               confidence=0.75, valence=valence, needs=needs,
                               ts=ts or time.time(), origin="perceive",
                               strength=0.55 + 0.35 * gate["score"], touch=True,
                               autosave=False)
            gate["node"] = (node or {}).get("id")
            self.gate_stats["stored"] = int(self.gate_stats.get("stored") or 0) + 1
        else:
            gate["node"] = None
            self.gate_stats["skipped"] = int(self.gate_stats.get("skipped") or 0) + 1
        self._save()
        return gate

    def sync_vault(self, entries: Iterable[Any]) -> Dict[str, Any]:
        """Project encrypted-vault memories into the field (idempotent)."""
        before = len(self.nodes)
        for entry in list(entries or []):
            content = str(getattr(entry, "content", "") or "")
            if not content:
                continue
            mtype = getattr(getattr(entry, "type", None), "value",
                            str(getattr(entry, "type", "")))
            kind = "fact" if mtype == "semantic" else "skill" if mtype == "procedural" else "episode"
            source = "user_said" if content.startswith("用户说：") else "self_inferred"
            self.encode(kind, content, source=source,
                        confidence=float(getattr(entry, "importance", 0.5) or 0.5),
                        ts=float(getattr(entry, "created_at", 0.0) or time.time()),
                        origin="vault", touch=False, autosave=False)
        added = max(0, len(self.nodes) - before)
        if added:
            self._save()
        return {"added": added, "total_nodes": len(self.nodes), "total_edges": len(self.edges)}

    # ── activation / recall ────────────────────────────────────────────
    def _need_relevance(self, node: Dict[str, Any], need_weights: Dict[str, float]) -> float:
        if not need_weights:
            return 0.0
        tagged = node.get("needs") if isinstance(node.get("needs"), dict) else {}
        total = sum(max(0.0, float(w)) for w in need_weights.values())
        if total <= 0:
            return 0.0
        raw = sum(float(tagged.get(need) or 0.0) * max(0.0, float(weight))
                  for need, weight in need_weights.items())
        return clamp(raw / max(1.0, total) * 1.5)

    def activate(self, cue: str, *, need_weights: Optional[Dict[str, float]] = None,
                 limit: int = 8, steps: int = 5, now: Optional[float] = None) -> Dict[str, Any]:
        """Run spreading activation from a cue and return ranked reconstructed traces."""
        cue = str(cue or "").strip()
        limit = max(1, min(20, int(limit or 8)))
        now = float(now if now is not None else time.time())
        need_weights = dict(need_weights or {})
        q_tokens = set(tokenize(cue))
        empty = {"results": [], "active_ids": [], "confidence": 0.0, "uncertain": True,
                 "seeds": [], "steps": steps, "query_coverage": 0.0}
        if not cue or not q_tokens or not self.nodes:
            return empty
        seeds: Dict[str, float] = {}
        for nid, node in self.nodes.items():
            tokens = set(tokenize(node.get("text") or ""))
            if not tokens:
                continue
            common = len(q_tokens & tokens)
            if not common:
                continue
            coverage = common / max(1, len(q_tokens))
            need_rel = self._need_relevance(node, need_weights)
            age_h = max(0.0, now - float(node.get("ts") or now)) / 3600.0
            recency = 0.5 ** (age_h / (24.0 * 30.0))
            confidence = float(node.get("confidence") or 0.6)
            strength = float(node.get("strength") or 0.6)
            seed = coverage * (0.55 + 0.20 * confidence + 0.15 * need_rel + 0.10 * recency) * strength
            seeds[nid] = round(clamp(seed), 5)
        if not seeds:
            return empty
        activation = dict(seeds)
        for _ in range(max(1, int(steps))):
            inflow: Dict[str, float] = defaultdict(float)
            for edge in self.edges.values():
                a, b = edge.get("a"), edge.get("b")
                if not a or not b:
                    continue
                weight = float(edge.get("weight") or 0.0)
                act_a = activation.get(a, 0.0)
                act_b = activation.get(b, 0.0)
                if act_a:
                    inflow[b] += weight * act_a
                if act_b:
                    inflow[a] += weight * act_b
            nxt: Dict[str, float] = {}
            candidates = set(activation) | set(inflow)
            for nid in candidates:
                value = (0.55 * activation.get(nid, 0.0)
                         + 0.45 * seeds.get(nid, 0.0)
                         + 0.35 * inflow.get(nid, 0.0))
                nxt[nid] = clamp(value)
            mean = sum(nxt.values()) / max(1, len(nxt))
            # Global inhibition: prevent runaway excitation from dense edges.
            activation = {nid: clamp(value - 0.08 * mean) for nid, value in nxt.items()
                          if value - 0.08 * mean >= 0.015 or nid in seeds}
        scored: List[Dict[str, Any]] = []
        for nid, act in activation.items():
            node = self.nodes.get(nid)
            if node is None or act < 0.03:
                continue
            need_rel = self._need_relevance(node, need_weights)
            final = act * (0.78 + 0.14 * float(node.get("confidence") or 0.6)
                           + 0.08 * need_rel)
            scored.append({
                "node_id": nid, "kind": "field",
                "text": str(node.get("text") or "")[:500],
                "score": round(final, 4), "activation": round(act, 4),
                "source": str(node.get("source") or ""),
                "verified": bool(node.get("verified")),
                "ts": node.get("ts"),
                "reconstructed": True,
                "recall_count": int(node.get("recall_count") or 0),
            })
        scored.sort(key=lambda item: (-item["score"], -item["activation"]))
        results = scored[:limit]
        top_tokens: set = set()
        for item in results[:3]:
            top_tokens |= set(tokenize(item.get("text") or ""))
        coverage = len(q_tokens & top_tokens) / max(1, len(q_tokens))
        verified_frac = (sum(1 for item in results[:3] if item.get("verified"))
                         / max(1, len(results[:3])))
        top_act = results[0]["activation"] if results else 0.0
        second_act = results[1]["activation"] if len(results) > 1 else 0.0
        margin = max(0.0, top_act - second_act)
        confidence = clamp(0.15 + 0.45 * top_act + 0.25 * coverage
                           + 0.15 * verified_frac + 0.10 * min(1.0, margin * 2.0), 0.0, 0.95)
        return {
            "results": results,
            "active_ids": [item["node_id"] for item in results],
            "confidence": round(confidence, 3),
            "uncertain": bool(confidence < 0.45 or not results),
            "seeds": list(seeds),
            "steps": int(steps),
            "query_coverage": round(coverage, 3),
        }

    def reinforce(self, active_ids: Iterable[str], cue: str = "", *,
                  now: Optional[float] = None, top: int = 5) -> Dict[str, Any]:
        """Reconsolidation: strengthen recalled traces and Hebbian-link them."""
        now = float(now if now is not None else time.time())
        ids = [str(nid) for nid in list(active_ids)[:max(1, int(top))] if str(nid) in self.nodes]
        if not ids:
            return {"reinforced": 0, "edges_added": 0}
        self.recall_count += 1
        for nid in ids:
            node = self.nodes[nid]
            node["recall_count"] = int(node.get("recall_count") or 0) + 1
            node["reconstruction_count"] = int(node.get("reconstruction_count") or 0) + 1
            node["last_recalled_at"] = round(now, 3)
            node["last_active"] = round(now, 3)
            node["last_cue"] = str(cue or "")[:80]
            node["strength"] = round(min(1.0, float(node.get("strength") or 0.6) + 0.03), 4)
        edges_added = 0
        for i, first in enumerate(ids):
            for second in ids[i + 1:]:
                key = "|".join(sorted((first, second)))
                edge = self.edges.get(key)
                if edge is None:
                    self.edges[key] = {"a": first, "b": second, "weight": 0.25,
                                       "kind": "co_recall"}
                    edges_added += 1
                else:
                    edge["weight"] = round(min(1.0, float(edge.get("weight") or 0.2) + 0.04), 4)
        self._save()
        return {"reinforced": len(ids), "edges_added": edges_added}

    def stats(self) -> Dict[str, Any]:
        kinds: Dict[str, int] = {}
        for node in self.nodes.values():
            kind = str(node.get("kind") or "episode")
            kinds[kind] = kinds.get(kind, 0) + 1
        size = 0
        try:
            size = self.path.stat().st_size if self.path.exists() else 0
        except Exception:  # noqa: BLE001
            pass
        return {"available": True, "schema": SCHEMA, "nodes": len(self.nodes),
                "edges": len(self.edges), "kinds": kinds, "bytes": size,
                "recall_count": self.recall_count, "gate": dict(self.gate_stats),
                "error": self.error}
