"""Cognitive Nervous System v2 — activity-based wiring graph.

Theory grounding (engineering analogies, not biological claims):
* Global Workspace Theory (Baars; Dehaene): competition -> selected content is
  broadcast to memory, self-model, action, narrative and stream.
* Predictive processing / active inference (Friston; Clark): perception and
  action carry predictions; reafference and prediction error drive learning.
* Core affect + appraisal (Russell; Barrett; Scherer): interoception and needs
  feed affect; affect feeds salience competition.
* Neurodynamics: winner-take-all competition, Hebbian/reconsolidation links,
  reflex arcs that bypass the slow loop, and neuromodulatory gain (arousal /
  energy) are represented as typed pathways with activity-based health.
* Cognitive psychology: limited attention, reconsolidation, retrieval-induced
  updating, and explicit uncertainty/metacognition belong to the dynamics loop.

This module is an instrumentation/topology layer: it records where real
signals travelled (ops in the sidecar fire the pathways they actually use).
A stage is "active" only after real activity — declarations do not count.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = "laap.ns.v1"
STAGES = ["感知", "世界/自我建模", "需求/目标", "工作空间", "推理",
          "规划", "行动", "反馈", "记忆/学习", "自我修改"]

KERNEL_NODES = {
    "life": "生命内核", "cognitive": "认知内核", "memory": "记忆内核",
    "model": "模型内核", "agency": "能动内核", "action": "行动内核",
    "learning": "学习内核", "evolution": "演化内核",
}
ORGAN_NODES = {
    "senses": "感受器总汇", "affect": "情绪评估", "needs": "需求/内驱",
    "workspace": "全局工作空间", "memory_field": "动态记忆场", "memory": "记忆系统",
    "predictor": "预测器", "ground_truth": "外部真值", "self_model": "自我模型",
    "identity_kernel": "身份内核", "voice": "声音内核", "relationship": "关系内核",
    "stream": "意识流", "body_v2": "身体图式v2", "action": "行动/效应器",
    "constraints": "权限/价值约束", "model_adapter": "模型适配器", "narrative": "自我叙事",
}

# Typed pathways. Stages map to the ten-loop inspection used by the kernel
# registry; an edge may contribute to one stage.
EDGES: List[Dict[str, Any]] = [
    {"id": "sense.extero", "source": "senses", "target": "cognitive", "kind": "afferent",
     "topic": "user.message", "stages": ["感知"], "weight": 0.8},
    {"id": "sense.tool", "source": "body_v2", "target": "cognitive", "kind": "afferent",
     "topic": "tool.result", "stages": ["感知"], "weight": 0.7},
    {"id": "intero.needs", "source": "body_v2", "target": "needs", "kind": "afferent",
     "topic": "interoception", "stages": ["需求/目标"], "weight": 0.6},
    {"id": "affect.needs", "source": "affect", "target": "needs", "kind": "appraisal",
     "topic": "affect", "stages": ["需求/目标"], "weight": 0.7},
    {"id": "affect.workspace", "source": "affect", "target": "workspace", "kind": "salience",
     "topic": "affect", "stages": ["工作空间"], "weight": 0.7},
    {"id": "needs.workspace", "source": "needs", "target": "workspace", "kind": "salience",
     "topic": "need.deficit", "stages": ["工作空间"], "weight": 0.9},
    {"id": "drive.intent", "source": "needs", "target": "agency", "kind": "appraisal",
     "topic": "drive", "stages": ["规划"], "weight": 0.6},
    {"id": "workspace.broadcast", "source": "workspace", "target": "cognitive", "kind": "broadcast",
     "topic": "broadcast", "stages": ["工作空间"], "weight": 1.0},
    {"id": "workspace.memory", "source": "workspace", "target": "memory_field", "kind": "broadcast",
     "topic": "memory.cue", "stages": ["工作空间"], "weight": 0.8},
    {"id": "memory.retrieve", "source": "memory_field", "target": "cognitive", "kind": "retrieval",
     "topic": "memory.activated", "stages": ["推理"], "weight": 0.8},
    {"id": "model.infer", "source": "workspace", "target": "model_adapter", "kind": "broadcast",
     "topic": "packet.served", "stages": ["推理"], "weight": 0.7},
    {"id": "model.predict", "source": "predictor", "target": "model", "kind": "predictive",
     "topic": "prediction.error", "stages": ["世界/自我建模"], "weight": 0.7},
    {"id": "intent.commit", "source": "cognitive", "target": "agency", "kind": "planning",
     "topic": "intention.commit", "stages": ["规划"], "weight": 0.7},
    {"id": "agency.plan", "source": "agency", "target": "action", "kind": "planning",
     "topic": "action.select", "stages": ["规划"], "weight": 0.7},
    {"id": "action.efferent", "source": "action", "target": "body_v2", "kind": "efferent",
     "topic": "action.begin", "stages": ["行动"], "weight": 0.9},
    {"id": "action.reafference", "source": "body_v2", "target": "predictor", "kind": "reafference",
     "topic": "action.result", "stages": ["反馈"], "weight": 0.9},
    {"id": "feedback.groundtruth", "source": "predictor", "target": "ground_truth", "kind": "feedback",
     "topic": "verification", "stages": ["反馈"], "weight": 0.8},
    {"id": "learning.update", "source": "predictor", "target": "self_model", "kind": "learning",
     "topic": "calibration", "stages": ["记忆/学习"], "weight": 0.7},
    {"id": "memory.update", "source": "cognitive", "target": "memory_field", "kind": "learning",
     "topic": "memory.encode", "stages": ["记忆/学习"], "weight": 0.7},
    {"id": "self.modify", "source": "self_model", "target": "identity_kernel", "kind": "integration",
     "topic": "self.review", "stages": ["自我修改"], "weight": 0.5},
    {"id": "stream.integrate", "source": "cognitive", "target": "stream", "kind": "integration",
     "topic": "frame", "stages": ["自我修改"], "weight": 0.6},
    {"id": "reflex.nociception", "source": "body_v2", "target": "action", "kind": "reflex",
     "topic": "nociception", "stages": ["行动"], "weight": 1.0},
    {"id": "reflex.permission", "source": "constraints", "target": "action", "kind": "reflex",
     "topic": "permission.deny", "stages": ["行动"], "weight": 1.0},
    {"id": "reflex.energy", "source": "body_v2", "target": "agency", "kind": "reflex",
     "topic": "energy.low", "stages": ["规划"], "weight": 0.8},
]

CHAINS: Dict[str, List[str]] = {
    "perceive_user": ["sense.extero", "intero.needs", "affect.needs", "needs.workspace",
                      "workspace.broadcast"],
    "perceive_tool": ["sense.tool", "intero.needs", "needs.workspace", "workspace.broadcast"],
    "recall": ["workspace.memory", "memory.retrieve"],
    "infer": ["model.infer"],
    "commit": ["drive.intent", "intent.commit", "agency.plan"],
    "action_feedback": ["action.efferent", "action.reafference", "feedback.groundtruth",
                        "model.predict", "learning.update", "memory.update", "self.modify"],
    "reflect": ["learning.update", "memory.update", "self.modify", "stream.integrate"],
    "remember": ["memory.update", "stream.integrate"],
    "wake": ["intero.needs", "model.predict"],
    "self_modify": ["self.modify", "stream.integrate"],
}

REFLEXES = {
    "nociception_inhibit": {"edge": "reflex.nociception", "action": "inhibit_until_recovery",
                            "note": "痛觉/失败反射：先停下、走恢复预案"},
    "permission_deny": {"edge": "reflex.permission", "action": "block",
                        "note": "权限拒绝反射：不绕过宿主授权"},
    "energy_prudence": {"edge": "reflex.energy", "action": "reduce_scope",
                        "note": "资源不足反射：缩小范围、先小步验证"},
}


class NervousSystem:
    """Persistent activity graph with traces, reflex arcs and loop coverage."""

    MAX_TRACES = 40

    def __init__(self, path: Path):
        self.path = Path(path)
        self.error = ""
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.edges: Dict[str, Dict[str, Any]] = {}
        self.traces: Dict[str, List[Dict[str, Any]]] = {}
        self.trace_order: List[str] = []
        self.dead_letters: List[Dict[str, Any]] = []
        self.reflex_stats: Dict[str, int] = {}
        self._build_graph()
        self._load()

    def _build_graph(self) -> None:
        for parent, labels in (("kernel", KERNEL_NODES), ("organ", ORGAN_NODES)):
            for node_id, label in labels.items():
                self.nodes[node_id] = {"id": node_id, "kind": parent, "label": label}
        for edge in EDGES:
            self.edges[edge["id"]] = {
                **edge, "activity": 0, "last_at": 0.0, "last_detail": "",
                "trace_count": 0,
            }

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
            self.error = "unsupported nervous system schema"
            return
        for edge_id, state in (loaded.get("edges") or {}).items():
            if edge_id not in self.edges or not isinstance(state, dict):
                continue
            target = self.edges[edge_id]
            target["activity"] = int(state.get("activity") or 0)
            target["last_at"] = float(state.get("last_at") or 0.0)
            target["last_detail"] = str(state.get("last_detail") or "")[:160]
            target["trace_count"] = int(state.get("trace_count") or 0)
        traces = loaded.get("traces") if isinstance(loaded.get("traces"), dict) else {}
        for trace_id, events in traces.items():
            if isinstance(events, list) and events:
                self.traces[str(trace_id)] = events[-100:]
        self.trace_order = [str(x) for x in (loaded.get("trace_order") or [])
                            if str(x) in self.traces][-self.MAX_TRACES:]
        self.dead_letters = [x for x in (loaded.get("dead_letters") or [])
                             if isinstance(x, dict)][-30:]
        self.reflex_stats = {str(k): int(v) for k, v in
                             (loaded.get("reflex_stats") or {}).items()}

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "schema": SCHEMA,
                "updated": round(time.time(), 3),
                "edges": {edge_id: {k: edge.get(k) for k in
                                    ("activity", "last_at", "last_detail", "trace_count")}
                          for edge_id, edge in self.edges.items()},
                "traces": {trace_id: self.traces.get(trace_id)
                           for trace_id in self.trace_order[-self.MAX_TRACES:]},
                "trace_order": self.trace_order[-self.MAX_TRACES:],
                "dead_letters": self.dead_letters[-30:],
                "reflex_stats": self.reflex_stats,
            }
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    # ── signals ────────────────────────────────────────────────────────
    def _new_trace_id(self) -> str:
        return "tr-" + uuid.uuid4().hex[:12]

    def dead_letter(self, topic: str, detail: str = "", error: str = "") -> Dict[str, Any]:
        entry = {"ts": round(time.time(), 3), "topic": str(topic or "")[:60],
                 "detail": str(detail or "")[:160], "error": str(error or "")[:160]}
        self.dead_letters = (self.dead_letters + [entry])[-30:]
        self._save()
        return entry

    def fire(self, edge_id: str, detail: str = "", payload: Optional[Dict[str, Any]] = None,
             trace_id: Optional[str] = None, save: bool = True) -> Optional[Dict[str, Any]]:
        edge = self.edges.get(edge_id)
        if edge is None:
            self.dead_letter("unknown_edge", detail, f"edge not found: {edge_id}")
            return None
        trace_id = trace_id or self._new_trace_id()
        now = round(time.time(), 3)
        event = {"trace_id": trace_id, "ts": now, "edge": edge_id,
                 "source": edge.get("source"), "target": edge.get("target"),
                 "kind": edge.get("kind"), "topic": edge.get("topic"),
                 "stages": list(edge.get("stages") or []),
                 "detail": str(detail or "")[:160],
                 "payload_keys": sorted((payload or {}).keys())[:12]
                 if isinstance(payload, dict) else []}
        edge["activity"] = int(edge.get("activity") or 0) + 1
        edge["last_at"] = now
        edge["last_detail"] = event["detail"]
        edge["trace_count"] = int(edge.get("trace_count") or 0) + 1
        self.traces.setdefault(trace_id, []).append(event)
        if trace_id not in self.trace_order:
            self.trace_order.append(trace_id)
        while len(self.trace_order) > self.MAX_TRACES:
            old = self.trace_order.pop(0)
            self.traces.pop(old, None)
        for old_trace in list(self.traces):
            if len(self.traces[old_trace]) > 100:
                self.traces[old_trace] = self.traces[old_trace][-100:]
        if save:
            self._save()
        return event

    def chain(self, name: str, detail: str = "",
              payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        edges = CHAINS.get(name)
        if not edges:
            self.dead_letter("unknown_chain", detail, f"chain not found: {name}")
            return {"ok": False, "chain": name, "trace_id": None, "fired": []}
        trace_id = self._new_trace_id()
        fired: List[str] = []
        for edge_id in edges:
            event = self.fire(edge_id, detail=detail, payload=payload, trace_id=trace_id,
                              save=False)
            if event:
                fired.append(edge_id)
        self._save()
        return {"ok": True, "chain": name, "trace_id": trace_id, "fired": fired}

    def reflex(self, name: str, detail: str = "",
               payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        spec = REFLEXES.get(name)
        if not spec:
            self.dead_letter("unknown_reflex", detail, f"reflex not found: {name}")
            return {"ok": False, "reflex": name}
        trace_id = self._new_trace_id()
        event = self.fire(spec["edge"], detail=detail, payload=payload,
                          trace_id=trace_id, save=False)
        self.reflex_stats[name] = int(self.reflex_stats.get(name) or 0) + 1
        self._save()
        return {"ok": True, "reflex": name, "action": spec["action"],
                "note": spec["note"], "trace_id": trace_id,
                "event": event}

    def trace(self, trace_id: str) -> List[Dict[str, Any]]:
        return list(self.traces.get(str(trace_id or ""), []))

    # ── inspection ─────────────────────────────────────────────────────
    def stages(self) -> List[Dict[str, Any]]:
        out = []
        for stage in STAGES:
            edges = [edge_id for edge_id, edge in self.edges.items()
                     if stage in (edge.get("stages") or [])]
            active = [edge_id for edge_id in edges
                      if int(self.edges[edge_id].get("activity") or 0) > 0]
            out.append({
                "stage": stage, "status": "active" if active else "idle",
                "activity": sum(int(self.edges[edge_id].get("activity") or 0) for edge_id in edges),
                "edges_active": active, "edges": edges,
            })
        return out

    def summary(self) -> Dict[str, Any]:
        stages = self.stages()
        loop_ok = sum(1 for stage in stages if stage["status"] == "active")
        active_edges = sum(1 for edge in self.edges.values()
                           if int(edge.get("activity") or 0) > 0)
        recent = []
        for trace_id in self.trace_order[-5:]:
            events = self.traces.get(trace_id) or []
            recent.append({
                "trace_id": trace_id,
                "ts": events[0]["ts"] if events else 0.0,
                "edges": [event["edge"] for event in events],
                "stages": sorted({stage for event in events for stage in event.get("stages") or []}),
            })
        line = (f"认知神经系统：10 段回路活跃 {loop_ok}/10；{active_edges}/{len(self.edges)} 条通路有真实信号；"
                f"dead-letter {len(self.dead_letters)}")
        return {
            "available": True, "schema": SCHEMA, "nodes": len(self.nodes),
            "kernels": len(KERNEL_NODES), "edges": len(self.edges),
            "edges_active": active_edges, "stages": stages,
            "loop_ok": loop_ok, "loop_total": len(STAGES),
            "loop_score": round(loop_ok / max(1, len(STAGES)), 3),
            "traces": len(self.trace_order), "recent_traces": recent,
            "dead_letters": len(self.dead_letters),
            "dead_letter_recent": self.dead_letters[-3:],
            "reflexes": dict(self.reflex_stats),
            "error": self.error, "line": line,
        }
