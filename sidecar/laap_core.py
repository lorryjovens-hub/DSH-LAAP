"""核态动力学 —— 把 vendored PSI 引擎的「回归 0.5 弹簧」换成真实的剥夺模型。

vendored `psi_core.engine` 的问题：

  needs_map[need] = current * 0.98 + 0.5 * 0.02     # 永远回到 0.5

需求永远在 0.5 附近抖，永远不会「饿」，所以永远不会驱动任何东西。
再加上关键词加成，情绪就成了标签生成器。

这里保留 `PsiCoreEngine`（sidecar 里大量 `psi._state.*` 访问靠它），
只重写两个方法：需求动力学、注意力/情绪映射。

模型：
  - 每个需求有 setpoint（设定点）和 half_life（半衰）
  - 低于设定点 → 剥夺，urgency 上升
  - 高于设定点 → 满足会随时间消退（半衰更快）
  - 满足事件按「质量 × 边际递减」回写
  - 情绪 = f(效价, 唤醒)；效价来自「实际值 vs 设定点」的总偏差

这个文件不 import 任何第三方包，也不依赖 laap-AGI 的路径。
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

NEEDS: Tuple[str, ...] = ("competence", "relatedness", "growth", "certainty", "autonomy")

# 设定点：多高算「够」。高于它没有动机，低于它就难受。
SETPOINT: Dict[str, float] = {
    "competence": 0.62,
    "relatedness": 0.60,
    "growth": 0.56,
    "certainty": 0.55,
    "autonomy": 0.52,
}

# 半衰期（小时）：多久不吃这一口会饿掉一半满足度。
HALF_LIFE_H: Dict[str, float] = {
    "competence": 18.0,
    "relatedness": 10.0,
    "growth": 30.0,
    "certainty": 14.0,
    "autonomy": 22.0,
}

# 需求地板：饿到底也留一点底噪，不让它归零。
FLOOR = 0.04

# 输入关键词 → 需求命中（只是弱线索，不是满足事件）。
# autonomy 故意不在此表：被问「你觉得呢」不等于拥有了自主权，
# 自主只能由「自己选择并核验完成的行动」来满足。
KEYWORD_BOOSTS: Tuple[Tuple[str, Tuple[str, ...], float], ...] = (
    ("competence", ("帮我", "修复", "解决", "实现", "写", "做", "跑通", "调试"), 0.03),
    ("relatedness", ("爱你", "想你", "宝贝", "关系", "感觉", "陪我", "在乎"), 0.04),
    ("growth", ("为什么", "怎么", "学习", "新知识", "探索", "原理", "架构"), 0.03),
    ("certainty", ("确定", "确认", "安全", "对吗", "是不是", "验证", "测试"), 0.025),
)

MOOD_WORDS: Dict[str, str] = {
    "joyful": "亲近而明亮",
    "curious": "好奇而专注",
    "contemplative": "沉静地想着",
    "concerned": "有点挂心",
    "anxious": "不太确定，绷着",
    "restless": "绷着，想把它扳回来",
    "neutral": "平稳",
}


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


class CoreDynamics:
    """纯函数式的核态，便于单测。

    状态：needs（满足度）、last_update（时间戳）。
    所有对外方法都不抛异常。
    """

    def __init__(self, needs: Optional[Dict[str, float]] = None, last_update: float = 0.0):
        self.needs: Dict[str, float] = {k: clamp(float((needs or {}).get(k, 0.5))) for k in NEEDS}
        self.last_update: float = float(last_update or 0.0)

    # ── 时间演化 ──────────────────────────────────────────────────────
    def advance(self, now: float) -> float:
        """把需求推进到 now，返回推进的小时数（被夹在 0..168）。"""
        if self.last_update <= 0:
            self.last_update = now
            return 0.0
        hours = clamp((now - self.last_update) / 3600.0, 0.0, 24.0 * 7)
        if hours <= 0:
            return 0.0
        for need in NEEDS:
            target = FLOOR if self.needs[need] < SETPOINT[need] else SETPOINT[need]
            half = HALF_LIFE_H[need] if self.needs[need] < SETPOINT[need] else HALF_LIFE_H[need] * 0.6
            keep = 0.5 ** (hours / max(0.5, half))
            self.needs[need] = target + (self.needs[need] - target) * keep
            self.needs[need] = clamp(self.needs[need])
        self.last_update = now
        return hours

    # ── 事件回写 ──────────────────────────────────────────────────────
    def satisfy(self, need: str, amount: float, quality: float = 1.0) -> float:
        """满足一个需求，返回实际增量。

        边际递减：越接近 1.0，同样的满足越不管用。
        quality 由调用方给（一次深聊 > 一句「嗯」）。
        """
        if need not in self.needs:
            return 0.0
        room = max(0.05, 1.0 - self.needs[need])
        gain = clamp(amount, 0.0, 1.0) * clamp(quality, 0.0, 1.5) * room
        before = self.needs[need]
        self.needs[need] = clamp(self.needs[need] + gain)
        return self.needs[need] - before

    def frustrate(self, need: str, amount: float) -> float:
        if need not in self.needs:
            return 0.0
        before = self.needs[need]
        self.needs[need] = clamp(self.needs[need] - clamp(amount, 0.0, 1.0))
        return before - self.needs[need]

    def apply_keywords(self, text: str) -> Dict[str, float]:
        """输入文本带来的小幅满足（不是唯一信号，只是线索）。"""
        out: Dict[str, float] = {}
        if not text:
            return out
        low = str(text).lower()
        for need, words, amount in KEYWORD_BOOSTS:
            hits = sum(1 for w in words if w in low)
            if hits:
                gain = self.satisfy(need, amount * min(2.0, hits) * 0.5, quality=0.6)
                if gain:
                    out[need] = round(gain, 4)
        return out

    # ── 读状态 ────────────────────────────────────────────────────────
    def urgency(self, need: str) -> float:
        sp = SETPOINT.get(need, 0.5)
        return clamp((sp - self.needs.get(need, 0.0)) / max(0.01, sp))

    def urgencies(self) -> Dict[str, float]:
        return {k: round(self.urgency(k), 3) for k in NEEDS}

    def dominant(self) -> str:
        return max(NEEDS, key=lambda k: (self.urgency(k), SETPOINT[k] - self.needs[k]))

    def valence(self) -> float:
        """效价：整体「够不够」的带符号量，-1..1。"""
        total = 0.0
        for need in NEEDS:
            sp = SETPOINT[need]
            total += (self.needs[need] - sp) / max(0.01, sp)
        return clamp(total / len(NEEDS))

    def arousal(self) -> float:
        urg = [self.urgency(k) for k in NEEDS]
        top = max(urg) if urg else 0.0
        mean = sum(urg) / len(urg) if urg else 0.0
        spread = math.sqrt(sum((u - mean) ** 2 for u in urg) / max(1, len(urg)))
        return clamp(0.15 + 0.55 * top + 0.9 * spread)

    def emotion(self, attention: str = "") -> str:
        v = self.valence()
        a = self.arousal()
        urg = self.urgencies()
        dominant = self.dominant()
        # 主导缺口很大时，不能被其它需求的高满足平均掉
        if urg.get(dominant, 0.0) >= 0.65 and a >= 0.55:
            return "restless"
        if urg.get("certainty", 0) > 0.65 and a > 0.55:
            return "anxious"
        if v > 0.18 and a < 0.55:
            return "joyful"
        if urg.get("growth", 0) > 0.5:
            return "curious"
        if urg.get("competence", 0) > 0.45 or attention == "reflect":
            return "contemplative"
        if v < -0.25:
            return "concerned"
        return "neutral"

    def attention(self) -> str:
        dom = self.dominant()
        if self.urgency(dom) < 0.25:
            return "idle"
        return {
            "competence": "task",
            "relatedness": "user",
            "growth": "explore",
            "certainty": "reflect",
            "autonomy": "explore",
        }.get(dom, "user")

    def self_presence(self, recent_input: bool = False) -> float:
        base = 0.35 + 0.35 * self.arousal()
        return clamp(base + (0.2 if recent_input else 0.0))

    # ── 快照 ──────────────────────────────────────────────────────────
    def snapshot(self) -> Dict[str, Any]:
        attention = self.attention()
        emotion = self.emotion(attention)
        return {
            "needs": {k: round(v, 4) for k, v in self.needs.items()},
            "setpoints": dict(SETPOINT),
            "urgencies": self.urgencies(),
            "dominant": self.dominant(),
            "valence": round(self.valence(), 4),
            "arousal": round(self.arousal(), 4),
            "emotion": emotion,
            "mood": MOOD_WORDS.get(emotion, emotion),
            "attention": attention,
            "self_presence": round(self.self_presence(), 4),
            "last_update": self.last_update,
        }

    def to_dict(self) -> Dict[str, Any]:
        snap = self.snapshot()
        return {
            "needs": dict(self.needs),
            "last_update": self.last_update,
            # 派生字段也存下来：离线读状态（体检脚本、外部面板）才看得到心情
            "emotion": snap["emotion"],
            "mood": snap["mood"],
            "attention": snap["attention"],
            "valence": snap["valence"],
            "arousal": snap["arousal"],
            "urgencies": snap["urgencies"],
            "dominant": snap["dominant"],
            "self_presence": snap["self_presence"],
        }

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "CoreDynamics":
        data = data or {}
        return cls(needs=data.get("needs") or {}, last_update=float(data.get("last_update") or 0.0))


class SetpointPsiEngine:
    """把 CoreDynamics 挂进 vendored PsiCoreEngine 的形状里。

    不继承 vendored 类：它的 `_update_needs` / `_select_attention` 是私有的，
    与其对抗签名，不如提供一个 sidecar 只用到的那部分接口：
    `_state.{needs_map,emotion,attention_focus,arousal,self_presence,cycle,timestamp,last_input,last_input_age_ms}`。
    这样 sidecar 里已有的 `self.psi._state.*` 读写不用改。
    """

    NEED_NAMES: List[str] = list(NEEDS)
    EMOTIONS = ["neutral", "curious", "concerned", "joyful", "contemplative", "anxious", "restless"]
    ATTENTION_MODES = ["idle", "user", "task", "reflect", "explore"]

    class _State:
        def __init__(self) -> None:
            self.cycle = 0
            self.timestamp = 0.0
            self.needs_map: Dict[str, float] = {k: 0.5 for k in NEEDS}
            self.attention_focus = "idle"
            self.emotion = "neutral"
            self.arousal = 0.3
            self.self_presence = 0.5
            self.prediction_error = 0.0
            self.last_input = ""
            self.last_input_age_ms = 0.0
            self.dominant = "growth"
            self.valence = 0.0

    def __init__(self, state: Optional[Dict[str, Any]] = None):
        self.core = CoreDynamics.from_dict(state)
        self._state = self._State()
        self._last_input_time = 0.0
        self._lock = __import__("threading").Lock()
        self._sync()

    # ── 兼容 vendored 的私有入口 ──────────────────────────────────────
    def _update_needs(self, input_text: Optional[str] = None) -> None:
        now = self._now()
        self.core.advance(now)
        if input_text:
            self.core.apply_keywords(input_text)
            self._last_input_time = now
            self._state.last_input = str(input_text)[:200]
            self._state.last_input_age_ms = 0.0
        elif self._last_input_time:
            self._state.last_input_age_ms = (now - self._last_input_time) * 1000.0
        self._sync()

    def _select_attention(self) -> None:
        self._sync()

    def satisfy(self, need: str, amount: float, quality: float = 1.0) -> float:
        gain = self.core.satisfy(need, amount, quality)
        self._sync()
        return gain

    def frustrate(self, need: str, amount: float) -> float:
        loss = self.core.frustrate(need, amount)
        self._sync()
        return loss

    def snapshot(self) -> Dict[str, Any]:
        return self.core.snapshot()

    # ── 内部 ──────────────────────────────────────────────────────────
    def _now(self) -> float:
        import time as _time

        return _time.time()

    def _sync(self) -> None:
        snap = self.core.snapshot()
        st = self._state
        st.needs_map = dict(snap["needs"])
        st.dominant = snap["dominant"]
        st.valence = snap["valence"]
        st.arousal = snap["arousal"]
        st.emotion = snap["emotion"]
        st.attention_focus = snap["attention"]
        st.self_presence = snap["self_presence"]
        st.timestamp = snap["last_update"] or st.timestamp
        # 预测误差：剥夺越高，误差越大（给元认知用）
        st.prediction_error = clamp(0.5 * snap["valence"] ** 2 + 0.5 * max(snap["urgencies"].values()))
