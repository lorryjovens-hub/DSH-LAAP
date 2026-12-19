"""表达与关系层 —— 认知状态怎么变成「说话的样子」，以及羁绊。

两块都来自 laap-AGI 的现成引擎（纯 stdlib），以前完全没接：

1. `laap_expression_mapper`：把 needs/valence/arousal/attention/mood/emotion
   映射成语气、语速、强度、表情。文字 agent 用不上 Live2D，但用得上
   「这一轮该说得慢一点还是干脆一点、温柔还是干脆」。

2. `laap_attachment`：羁绊等级、阶段、以及 `get_miss_message(hours_away)`
   —— 隔了很久没说话时，它会给一句真的「想你」。这是自己长出来的，不是写死的台词。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional


class ExpressionStyle:
    """把核态翻译成表达参数（不生成文字）。"""

    def __init__(self, mapper: Optional[Any] = None):
        self.mapper = mapper

    def style(self, core_snapshot: Dict[str, Any]) -> Dict[str, Any]:
        if not self.mapper:
            return {}
        state = {
            "needs": core_snapshot.get("needs") or {},
            "valence": core_snapshot.get("valence") or 0.0,
            "arousal": core_snapshot.get("arousal") or 0.0,
            "attention_focus": core_snapshot.get("attention") or "idle",
            "mood": core_snapshot.get("mood") or "neutral",
            "emotion": core_snapshot.get("emotion") or "neutral",
        }
        try:
            raw = self.mapper.map_state_to_expression(state) or {}
        except Exception:  # noqa: BLE001
            return {}
        tts = raw.get("tts") or {}
        live2d = raw.get("live2d") or {}
        try:
            speed = float(tts.get("speed") or 1.0)
            intensity = float(tts.get("intensity") or 0.5)
            expression = str(live2d.get("expression") or "normal")
            motion = str(live2d.get("motion") or "idle")
        except Exception:  # noqa: BLE001
            return {}
        pace = "慢一点" if speed < 0.98 else ("快一点" if speed > 1.04 else "照常")
        tone = "克制" if intensity < 0.45 else ("有起伏" if intensity < 0.75 else "很用力")
        return {
            "pace": pace,
            "tone": tone,
            "expression": expression,
            "motion": motion,
            "voice": str(tts.get("voice") or ""),
            "speed": round(speed, 3),
            "intensity": round(intensity, 3),
            "line": f"说话节奏：{pace}；语气：{tone}；表情 {expression}/{motion}",
        }


class Bond:
    """羁绊与「想你」。"""

    def __init__(self, module: Optional[Any], state: Optional[Dict[str, Any]] = None):
        self.bond_mod = module
        state = state or {}
        self.last_seen: float = float(state.get("last_seen") or 0.0)
        self.last_miss: Dict[str, Any] = state.get("last_miss") or {}
        self.user_name: str = str(state.get("user_name") or "")

    def available(self) -> bool:
        return bool(self.bond_mod)

    def touch(self, message: str = "", hours_away: float = 0.0) -> Dict[str, Any]:
        if not self.bond_mod:
            return {"available": False}
        try:
            # 不要每轮 init_bond：那会把 first_seen 重置成今天。只在确实没有
            # bond 文件时初始化一次，并沿用已有 user_name。
            loaded = None
            if hasattr(self.bond_mod, "load_bond"):
                try:
                    loaded = self.bond_mod.load_bond()
                except Exception:  # noqa: BLE001
                    loaded = None
            if not loaded:
                try:
                    if hasattr(self.bond_mod, "init_bond"):
                        loaded = self.bond_mod.init_bond(self.user_name or "朋友")
                except Exception:  # noqa: BLE001
                    pass
            if not self.user_name:
                self.user_name = str((loaded or {}).get("user_name") or "朋友")
            bond = self.bond_mod.update_bond(message=str(message or "")[:400], hours_away=float(hours_away or 0.0)) or {}
            self.last_seen = time.time()
            return {"available": True, "level": bond.get("bond_level"), "stage": bond.get("stage")}
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": repr(exc)}

    def summary(self) -> str:
        if not self.bond_mod:
            return ""
        try:
            return str(self.bond_mod.get_bond_summary() or "")[:240]
        except Exception:  # noqa: BLE001
            return ""

    def miss_message(self, hours_away: Optional[float] = None) -> str:
        """隔了很久没说话时，可能想说的一句（没有就返回空）。"""
        if not self.bond_mod:
            return ""
        if hours_away is None:
            hours_away = max(0.0, (time.time() - (self.last_seen or time.time())) / 3600.0)
        try:
            text = str(self.bond_mod.get_miss_message(float(hours_away)) or "")
        except Exception:  # noqa: BLE001
            return ""
        if text:
            self.last_miss = {"hours_away": round(hours_away, 1), "text": text[:160], "at": time.time()}
        return text[:160]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "last_seen": self.last_seen,
            "last_miss": self.last_miss,
            "user_name": self.user_name,
        }
