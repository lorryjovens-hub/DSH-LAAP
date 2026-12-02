"""元认知层 —— 偏差检测与反思触发。

vendored `meta_cognitive.MetaCognitiveMonitor` 早就在仓库里，但从来没人喂它：
它要的是「一个认知片段」（开始 → 推理步骤 → 行动结果 → 结束），
结束时会自动跑偏差检测（确认偏差/锚定/情绪化/过度自信/推理不足）和反思触发。

这里把它包成 turn 级生命周期：
  perceive(用户说话)  → begin(context)
  reflect(收尾)       → record_action + finish → 拿自报与偏差分布
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional


class MetaView:
    def __init__(self, monitor: Optional[Any], state: Optional[Dict[str, Any]] = None):
        self.mon = monitor
        state = state or {}
        self.episodes: int = int(state.get("episodes") or 0)
        self.last_report: Dict[str, Any] = state.get("last_report") or {}
        self.recent_biases: List[Dict[str, Any]] = list(state.get("recent_biases") or [])[-20:]
        self.last_reflection: str = str(state.get("last_reflection") or "")

    # ── 片段生命周期 ─────────────────────────────────────────────────
    def begin(self, context: str) -> None:
        if not self.mon:
            return
        try:
            self.mon.start_episode(str(context or "")[:200])
        except Exception:  # noqa: BLE001
            pass

    def note(self, step: str) -> None:
        if not self.mon:
            return
        try:
            self.mon.record_reasoning(str(step or "")[:200])
        except Exception:  # noqa: BLE001
            pass

    def finish(self, action: str, outcome: str, confidence: float = 0.6) -> Dict[str, Any]:
        """结束当前片段，返回这次检出的偏差。"""
        if not self.mon:
            return {"available": False, "biases": []}
        try:
            self.mon.record_action(str(action or "")[:200], str(outcome or "")[:200], float(confidence))
            episode = self.mon.end_episode()
            self.episodes += 1
            biases: List[str] = []
            detected = getattr(self.mon, "cognitive_biases_detected", []) or []
            if detected:
                latest = detected[-1]
                if episode is not None and latest.get("episode_id") == getattr(episode, "episode_id", None):
                    biases = list(latest.get("biases") or [])
                    self.recent_biases.append(
                        {"episode_id": latest.get("episode_id"), "biases": biases, "at": latest.get("timestamp")}
                    )
                    self.recent_biases = self.recent_biases[-20:]
            return {"available": True, "episode_id": getattr(episode, "episode_id", None), "biases": biases}
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": repr(exc), "biases": []}

    # ── 读 ───────────────────────────────────────────────────────────
    def report(self) -> Dict[str, Any]:
        if not self.mon:
            return {"available": False}
        try:
            data = self.mon.get_self_report() or {}
            self.last_report = data
            return {"available": True, **data}
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": repr(exc)}

    def introspection(self) -> str:
        if not self.mon:
            return ""
        try:
            text = str(self.mon.generate_introspection_prompt() or "")
            self.last_reflection = text[:600]
            return text[:600]
        except Exception:  # noqa: BLE001
            return ""

    def bias_line(self) -> str:
        """一句话：最近有没有稳定的偏差倾向。"""
        counts: Dict[str, int] = {}
        for entry in self.recent_biases:
            for bias in entry.get("biases") or []:
                counts[str(bias)] = counts.get(str(bias), 0) + 1
        if not counts:
            return ""
        name = {
            "confirmation_bias": "确认偏差",
            "anchoring_bias": "锚定偏差",
            "emotional_bias": "情绪化判断",
            "overconfidence": "过度自信",
            "insufficient_reasoning": "推理步骤不足",
        }
        top = sorted(counts.items(), key=lambda kv: -kv[1])[:2]
        return "、".join(f"{name.get(k, k)}×{v}" for k, v in top)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "episodes": self.episodes,
            "last_report": self.last_report,
            "recent_biases": self.recent_biases[-20:],
            "last_reflection": self.last_reflection[:600],
        }
