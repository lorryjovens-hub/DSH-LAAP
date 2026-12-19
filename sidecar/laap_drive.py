"""驱动层 —— 把「需求」翻译成「想要」。

断层在哪：
  以前 need 只变成 prompt 里一行形容词，什么都不驱动。
  这里把 need 的剥夺翻译成 drive（内驱力），drive 竞争后产出 intention（意图），
  意图可以变成承诺（commitment），完成/放弃都要记账。

一条硬规矩：**驱动层不写台词。**
  它只回答「什么时候、为了什么、想做什么类的事」，具体怎么说由模型决定。
  laap-AGI 的 aris_desire_engine 里那套「晚上好宝贝，好想跟你分享」就是反例——
  那不是内驱，是定时播报。
"""

from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from laap_core import CoreDynamics, clamp

# drive → 需求、想做的事、冷却（小时）、基础权重
DRIVES: Dict[str, Dict[str, Any]] = {
    "connection": {
        "need": "relatedness",
        "action": "想联系一下、说说话",
        "cooldown_h": 4.0,
        "weight": 1.0,
    },
    "exploration": {
        "need": "growth",
        "action": "想学点新东西、看看外面",
        "cooldown_h": 8.0,
        "weight": 0.9,
    },
    "mastery": {
        "need": "competence",
        "action": "想做成一件事、把难的扛下来",
        "cooldown_h": 6.0,
        "weight": 0.95,
    },
    "order": {
        "need": "certainty",
        "action": "想把没弄清的事弄清、把没收尾的收尾",
        "cooldown_h": 3.0,
        "weight": 0.85,
    },
    "freedom": {
        "need": "autonomy",
        "action": "想自己拿主意、不想被安排",
        "cooldown_h": 6.0,
        "weight": 0.8,
    },
}

SURFACE_THRESHOLD = 0.55  # urgency 超过它才值得开口
GLOBAL_MIN_GAP_S = 1800.0  # 两次「冒出来」之间至少 30 分钟
MAX_COMMITMENTS = 50
MAX_PENDING_AGE_H = 24.0  # 没人接下的意图过期，重新竞争，避免旧意图挂死


def _short_id(prefix: str, *parts: Any) -> str:
    raw = "|".join(str(p) for p in parts)
    return f"{prefix}-{hashlib.sha1(raw.encode('utf-8')).hexdigest()[:8]}"


@dataclass
class Intention:
    """一条「我此刻想做点什么」的意图。

    注意没有 message/台词字段：那是表达层的事。
    """

    id: str
    drive: str
    need: str
    why: str
    action: str
    urgency: float
    score: float = 0.0
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    surfaced_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "drive": self.drive,
            "need": self.need,
            "why": self.why,
            "action": self.action,
            "urgency": round(self.urgency, 3),
            "score": round(self.score, 3),
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "surfaced_at": self.surfaced_at,
        }


class DriveEngine:
    """需求剥夺 → 意图竞争 → 承诺 → 回写。"""

    def __init__(self, core: CoreDynamics, state: Optional[Dict[str, Any]] = None):
        self.core = core
        state = state or {}
        self.last_surfaced: Dict[str, float] = {
            str(k): float(v) for k, v in (state.get("last_surfaced") or {}).items()
        }
        self.urgency_bias: Dict[str, float] = {
            str(k): float(v) for k, v in (state.get("urgency_bias") or {}).items()
        }
        self.commitments: List[Dict[str, Any]] = list(state.get("commitments") or [])[-MAX_COMMITMENTS:]
        self.pending: Optional[Dict[str, Any]] = state.get("pending") or None
        self._last_surface_at = float(state.get("last_surface_at") or 0.0)
        self.history: List[Dict[str, Any]] = list(state.get("history") or [])[-60:]

    # ── 生成候选 ─────────────────────────────────────────────────────
    def candidates(self, now: float) -> List[Intention]:
        out: List[Intention] = []
        for drive, cfg in DRIVES.items():
            need = cfg["need"]
            urgency = self.core.urgency(need)
            if urgency <= 0.15:
                continue
            cooldown = float(cfg["cooldown_h"]) * 3600.0
            since = now - self.last_surfaced.get(drive, 0.0)
            if since < cooldown:
                continue
            cur = self.core.needs.get(need, 0.0)
            sp = self.core_setpoint(need)
            hours = self._hungry_hours(need, cur)
            why = (
                f"{need} 掉到 {cur:.2f}（设定点 {sp:.2f}），"
                f"大约饿了 {hours:.1f} 小时，urgency {urgency:.2f}"
            )
            out.append(
                Intention(
                    id=_short_id("int", drive, int(now / 3600)),
                    drive=drive,
                    need=need,
                    why=why,
                    action=str(cfg["action"]),
                    urgency=urgency,
                )
            )
        return out

    @staticmethod
    def core_setpoint(need: str) -> float:
        from laap_core import SETPOINT

        return SETPOINT.get(need, 0.5)

    def _hungry_hours(self, need: str, current: float) -> float:
        from laap_core import FLOOR, HALF_LIFE_H, SETPOINT

        sp = SETPOINT.get(need, 0.5)
        half = HALF_LIFE_H.get(need, 12.0)
        ratio = max(0.001, (sp - FLOOR) / max(0.001, current - FLOOR))
        return max(0.0, half * math.log2(ratio))

    # ── 竞争 ─────────────────────────────────────────────────────────
    def compete(self, candidates: List[Intention], now: float) -> Optional[Intention]:
        """winner-take-all + 侧抑制：只留下一个最强的意图。"""
        if not candidates:
            return None
        if self._last_surface_at and now - self._last_surface_at < GLOBAL_MIN_GAP_S:
            return None
        scored: List[Intention] = []
        for item in candidates:
            weight = float(DRIVES[item.drive]["weight"])
            bias = self.urgency_bias.get(item.drive, 0.0)
            score = item.urgency * weight * (1.0 + clamp(bias, -0.5, 0.5))
            # 承诺未兑现的 drive 有额外压力
            open_same = [c for c in self.commitments if c.get("drive") == item.drive and c.get("status") == "open"]
            score *= 1.0 + 0.15 * len(open_same)
            item.score = score
            scored.append(item)
        scored.sort(key=lambda i: -i.score)
        best = scored[0]
        if best.urgency < SURFACE_THRESHOLD:
            return None
        return best

    def tick(self, now: Optional[float] = None) -> Optional[Intention]:
        """一次驱动滴答：先让核态随时间演化，再竞争出唯一意图。"""
        now = now or time.time()
        if self.pending:
            created = float(self.pending.get("created_at") or 0.0)
            if created and now - created > MAX_PENDING_AGE_H * 3600.0:
                self.history.append({**self.pending, "kind": "expired"})
                self.history = self.history[-60:]
                self.pending = None
        self.core.advance(now)
        candidates = self.candidates(now)
        winner = self.compete(candidates, now)
        if winner:
            winner.surfaced_at = now
            self.pending = winner.to_dict()
            self.last_surfaced[winner.drive] = now
            self._last_surface_at = now
            self.history.append({**winner.to_dict(), "kind": "surfaced"})
            self.history = self.history[-60:]
        return winner

    # ── 承诺 ─────────────────────────────────────────────────────────
    def commit(self, intention: Dict[str, Any], summary: str = "",
               due: float = 0.0) -> Dict[str, Any]:
        now = time.time()
        existing = next(
            (
                c
                for c in self.commitments
                if c.get("drive") == intention.get("drive")
                and c.get("status") == "open"
                and now - float(c.get("created_at") or 0) < 86400 * 3
            ),
            None,
        )
        if existing:
            existing["summary"] = summary or existing.get("summary") or ""
            return {"ok": True, "commitment": existing, "duplicate": True}
        record = {
            "id": _short_id("cm", intention.get("drive"), int(now)),
            "drive": intention.get("drive"),
            "need": intention.get("need"),
            "why": intention.get("why"),
            "action": intention.get("action"),
            "summary": str(summary or "")[:240],
            "status": "open",
            "created_at": now,
            "closed_at": 0.0,
            "due": float(due or 0.0),
            "note": "",
        }
        if record["drive"] == "freedom":
            # 自己选定并接下一个承诺，本身就是一次很小的自主行使；
            # 完整的满足仍然要等它被做完并关闭。
            gain = self.core.satisfy("autonomy", 0.03, quality=0.6)
            record["need_gain"] = round(gain, 4)
        self.commitments.append(record)
        self.commitments = self.commitments[-MAX_COMMITMENTS:]
        self.pending = None
        self.history.append({**record, "kind": "committed"})
        return {"ok": True, "commitment": record, "duplicate": False}

    def close(self, commitment_id: str, outcome: str = "done", note: str = "", quality: float = 0.8) -> Dict[str, Any]:
        now = time.time()
        target = next((c for c in self.commitments if c.get("id") == commitment_id), None)
        if not target:
            return {"ok": False, "error": "没有这个承诺"}
        if target.get("status") != "open":
            return {"ok": True, "commitment": target, "already_closed": True}
        target["status"] = "done" if outcome != "abandoned" else "abandoned"
        target["closed_at"] = now
        target["note"] = str(note or "")[:240]
        need = str(target.get("need") or "")
        gain = 0.0
        if target["status"] == "done" and need:
            gain = self.core.satisfy(need, 0.22, quality=clamp(quality, 0.2, 1.2))
        elif need:
            # 放弃不满足，但也不再焦虑到顶——承认它，降低一点 certainty 缺口
            self.core.frustrate(need, 0.02)
        self.history.append({**target, "kind": "closed", "gain": round(gain, 3)})
        return {"ok": True, "commitment": target, "need_gain": round(gain, 3)}

    # ── 读 ───────────────────────────────────────────────────────────
    def open_commitments(self) -> List[Dict[str, Any]]:
        return [c for c in self.commitments if c.get("status") == "open"]

    def apply_outcome(self, success: bool, intensity: float = 1.0,
                      basis: str = "unspecified") -> Dict[str, float]:
        """行动结果回写需求 —— 按核验来源分层，不把「调用没报错」当真实成功。

        basis: independent（独立真值）、unverified_execution_ok、self_report、
        execution_failure、unspecified。growth 不由一般行动结果满足，只由
        真正的学习事件（写入新事实/技能、巩固出新知识）满足。
        """
        gains: Dict[str, float] = {}
        verified = basis == "independent"
        strength = 1.0 if verified else 0.35
        if success:
            comp = self.core.satisfy("competence", 0.10 * intensity * strength,
                                     quality=0.9 if verified else 0.5)
            cert = self.core.satisfy("certainty", 0.05 * intensity * strength,
                                     quality=0.8 if verified else 0.5)
            if comp:
                gains["competence"] = comp
            if cert:
                gains["certainty"] = cert
        else:
            fail_strength = 1.0 if verified else 0.5
            cert = self.core.frustrate("certainty", 0.06 * intensity * fail_strength)
            comp = self.core.frustrate("competence", 0.04 * intensity * fail_strength)
            if cert:
                gains["certainty"] = -cert
            if comp:
                gains["competence"] = -comp
        return {k: round(v, 4) for k, v in gains.items() if abs(v) > 1e-6}

    def status(self) -> Dict[str, Any]:
        now = time.time()
        return {
            "drives": {
                drive: {
                    "need": cfg["need"],
                    "urgency": round(self.core.urgency(cfg["need"]), 3),
                    "cooldown_left_h": round(
                        max(0.0, float(cfg["cooldown_h"]) - (now - self.last_surfaced.get(drive, 0.0)) / 3600.0),
                        2,
                    ),
                }
                for drive, cfg in DRIVES.items()
            },
            "pending": self.pending,
            "open_commitments": self.open_commitments(),
            "closed_count": sum(1 for c in self.commitments if c.get("status") != "open"),
            "last_surface_at": self._last_surface_at,
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "last_surfaced": dict(self.last_surfaced),
            "urgency_bias": dict(self.urgency_bias),
            "commitments": self.commitments[-MAX_COMMITMENTS:],
            "pending": self.pending,
            "last_surface_at": self._last_surface_at,
            "history": self.history[-60:],
        }
