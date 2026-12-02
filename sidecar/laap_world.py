"""世界模型层 —— 人/事/关系的结构化理解。

vendored `laap.agi.world_model.UnifiedWorldModel` 有实体、关系、预测、反事实，
但它的 `save/load` 默认路径在源码里被脱敏成 `<LOCAL_PATH_REDACTED>`，
所以**必须显式传 path**，否则会往一个不存在的目录写。

这里只做三件诚实的事：
  1. 把记住的事实（subject, predicate, object）落成实体 + 关系
  2. 把用户说的话里出现过的实体挂进世界
  3. 查询/预测：只返回模型真有的东西，查不到就说没有
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional


class WorldView:
    def __init__(self, world: Optional[Any], path: Path, state: Optional[Dict[str, Any]] = None):
        self.world = world
        self.path = Path(path)
        state = state or {}
        self.notes: List[Dict[str, Any]] = list(state.get("notes") or [])[-40:]
        self.last_save: float = float(state.get("last_save") or 0.0)
        self.entity_count: int = int(state.get("entity_count") or 0)

    # ── 写入 ─────────────────────────────────────────────────────────
    def note_fact(self, subject: str, predicate: str, obj: str) -> Dict[str, Any]:
        """把一条事实变成世界里的实体和关系。"""
        if not self.world:
            return {"ok": False, "reason": "world model unavailable"}
        subject, predicate, obj = str(subject or "").strip(), str(predicate or "related_to"), str(obj or "").strip()
        if not subject or not obj:
            return {"ok": False, "reason": "subject/object empty"}
        try:
            a = self._ensure_entity(subject)
            b = self._ensure_entity(obj)
            if a and b:
                relation_ok = True
                try:
                    # predicate 必须是 RelationType 的合法值，否则引擎会抛 ValueError
                    self.world.add_relation(a, b, relation_type=predicate, strength=0.7)
                except Exception:
                    try:
                        self.world.add_relation(a, b, strength=0.7)  # 退回 UNKNOWN，不丢关系
                    except Exception as exc:  # noqa: BLE001
                        relation_ok = False
                        self.last_error = repr(exc)
                if not relation_ok:
                    return {"ok": False, "error": getattr(self, "last_error", "relation failed")}
            self.notes.append(
                {"kind": "fact", "subject": subject, "predicate": predicate, "object": obj, "at": time.time()}
            )
            self.notes = self.notes[-40:]
            self.entity_count = len(getattr(self.world, "entities", {}) or {})
            return {"ok": True, "entities": self.entity_count}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)}

    def note_mention(self, name: str, entity_type: str = "person") -> Dict[str, Any]:
        if not self.world or not name:
            return {"ok": False}
        try:
            eid = self._ensure_entity(name, entity_type)
            self.entity_count = len(getattr(self.world, "entities", {}) or {})
            return {"ok": bool(eid), "entity": eid}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)}

    def _ensure_entity(self, name: str, entity_type: str = "unknown") -> Optional[str]:
        entities = getattr(self.world, "entities", {}) or {}
        for eid, entity in entities.items():
            if str(getattr(entity, "name", "")).lower() == name.lower():
                return str(eid)
        try:
            result = self.world.add_entity(name, entity_type)
        except Exception:  # noqa: BLE001
            return None
        if result is None:
            return None
        return str(getattr(result, "id", result))

    # ── 读 ───────────────────────────────────────────────────────────
    def query(self, text: str) -> Dict[str, Any]:
        if not self.world:
            return {"available": False}
        try:
            raw = self.world.query(str(text or "")) or {}
            return {"available": True, "result": self._shrink(raw)}
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": repr(exc)}

    def predict(self, entity: str, horizon: float = 1.0) -> Dict[str, Any]:
        if not self.world:
            return {"available": False}
        try:
            eid = self._ensure_entity(entity)
            if not eid:
                return {"available": True, "result": None, "reason": "没见过这个实体"}
            sim = self.world.predict(eid, horizon=horizon)
            return {"available": True, "result": self._shrink(getattr(sim, "__dict__", sim))}
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": repr(exc)}

    @staticmethod
    def _shrink(value: Any) -> Any:
        try:
            text = repr(value)
        except Exception:  # noqa: BLE001
            return None
        return text[:600]

    def summary(self) -> Dict[str, Any]:
        entities = getattr(self.world, "entities", {}) if self.world else {}
        relations = getattr(self.world, "relations", {}) if self.world else {}
        return {
            "available": bool(self.world),
            "entities": len(entities or {}),
            "relations": len(relations or {}),
            "recent_notes": len(self.notes),
        }

    # ── 持久化 ───────────────────────────────────────────────────────
    def save(self) -> bool:
        if not self.world:
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.world.save(str(self.path))  # 显式路径，不用脱敏后的默认值
            self.last_save = time.time()
            return True
        except Exception:  # noqa: BLE001
            return False

    def to_dict(self) -> Dict[str, Any]:
        entities = getattr(self.world, "entities", {}) or {}
        relations = getattr(self.world, "relations", {}) or {}
        return {
            "notes": self.notes[-40:],
            "last_save": self.last_save,
            "entity_count": len(entities),
            "entities": len(entities),
            "relations": len(relations),
        }
