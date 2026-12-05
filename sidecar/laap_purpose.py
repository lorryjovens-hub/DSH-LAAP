"""目的机制：她自己想说点什么（移植 surfcore kernel/purpose 的四条思想）。

来源：Mieksido/surfcore dev 分支 kernel/purpose/index.js（0.8.11-dev.1），
去掉了渠道相关内容，只保留对 LAAP 有用的部分，并改成纯 Python 状态机：

  ① 驱动向量：分享/提问/邀请/倾诉/好奇/跟进 六条通道，各自不同的上升速率
  ② 目标假设：候选带归属、置信度、理由；不是"看到就想要"
  ③ 观察账本：同一话题在 topic_repeat_s 内不重复主动说
  ④ 闭环反馈：接受/拒绝会改置信度，猜测不会永久变成欲望

另外两条不变量也照抄：
  · 安静时段不打扰（23:30–08:30）
  · 投递出去就先占当日次数（模型回合已经花钱了，不管最后有没有发）

本模块不碰渠道、不发消息、不调模型：它只回答"此刻该不该、值不值得开口"，
说什么由模型决定。
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

CHANNELS = ("share", "ask", "invite", "confide", "curious", "followup")

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "quiet_start": "23:30",
    "quiet_end": "08:30",
    "max_per_day": 4,
    "min_gap_s": 3600.0,
    "first_delay_s": 1800.0,
    "pending_ttl_s": 7200.0,
    "topic_repeat_s": 6 * 3600.0,
    "threshold": 0.6,
}

# 每小时上升速率：好奇涨得最快，倾诉最慢
RISE_PER_HOUR = {
    "share": 0.012,
    "ask": 0.010,
    "invite": 0.008,
    "confide": 0.006,
    "curious": 0.018,
    "followup": 0.009,
}
DRIVE_MIN = 0.05
DRIVE_MAX = 1.0
DRIVE_START = {
    "share": 0.40,
    "ask": 0.30,
    "invite": 0.30,
    "confide": 0.20,
    "curious": 0.50,
    "followup": 0.20,
}

CHANNEL_LABEL = {
    "share": "想分享点什么",
    "ask": "想问一句",
    "invite": "想约你一起做件事",
    "confide": "想说点心里话",
    "curious": "对某件事好奇",
    "followup": "想跟进之前那件事",
}


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, float(value)))


def _minutes_of_day(now: float, tz_offset: float = 0.0) -> int:
    t = time.gmtime(now + tz_offset)
    return t.tm_hour * 60 + t.tm_min


def _hhmm_minutes(text: str) -> int:
    try:
        hour, minute = str(text).split(":")[:2]
        return int(hour) * 60 + int(minute)
    except Exception:  # noqa: BLE001
        return 0


def local_day_key(now: float, tz_offset: float = 0.0) -> str:
    t = time.gmtime(now + tz_offset)
    return f"{t.tm_year:04d}-{t.tm_mon:02d}-{t.tm_mday:02d}"


def in_quiet_hours(now: float, start: str = "23:30", end: str = "08:30", tz_offset: float = 0.0) -> bool:
    now_m = _minutes_of_day(now, tz_offset)
    start_m = _hhmm_minutes(start)
    end_m = _hhmm_minutes(end)
    if start_m == end_m:
        return False
    if start_m < end_m:
        return start_m <= now_m < end_m
    return now_m >= start_m or now_m < end_m


def topic_key(text: str) -> str:
    """去标点空白取前 16 字，只用于"别重复"，不是语义理解。"""
    cleaned = re.sub(r"[\s\W_]+", "", str(text or "").lower())
    return cleaned[:16]


class PurposeEngine:
    """目的机制的状态机。所有方法纯内存计算，调用方负责持久化。"""

    def __init__(self, state: Optional[Dict[str, Any]] = None, tz_offset: float = 0.0) -> None:
        state = state or {}
        self.config = dict(DEFAULT_CONFIG)
        for key, value in (state.get("config") or {}).items():
            if key in self.config:
                self.config[key] = value
        self.tz_offset = tz_offset
        self.day = str(state.get("day") or "")
        self.count_today = int(state.get("count_today") or 0)
        self.last_fire_at = float(state.get("last_fire_at") or 0.0)
        self.last_tick_at = float(state.get("last_tick_at") or 0.0)
        self.started_at = float(state.get("started_at") or 0.0)
        drives = dict(state.get("drives") or {})
        self.drives = {ch: clamp(drives.get(ch, DRIVE_START[ch])) for ch in CHANNELS}
        self.pending: List[Dict[str, Any]] = [dict(x) for x in (state.get("pending") or []) if isinstance(x, dict)]
        self.history: List[Dict[str, Any]] = [dict(x) for x in (state.get("history") or []) if isinstance(x, dict)][-40:]
        self.last_skip: Optional[Dict[str, Any]] = state.get("last_skip")
        now = time.time()
        if not self.started_at:
            self.started_at = now
        if not self.last_tick_at:
            self.last_tick_at = now
        self._rollover(now)

    # ── 基础 ──────────────────────────────────────────────────────────
    def _rollover(self, now: float) -> None:
        key = local_day_key(now, self.tz_offset)
        if key != self.day:
            self.day = key
            self.count_today = 0

    def _prune(self, now: float) -> None:
        ttl = float(self.config["pending_ttl_s"])
        self.pending = [x for x in self.pending if now - float(x.get("created_at") or 0) <= ttl]

    # ── 演化 ──────────────────────────────────────────────────────────
    def tick(self, now: Optional[float] = None) -> None:
        """驱动按各自速率上涨；跨天先归零当日次数。"""
        now = time.time() if now is None else float(now)
        dt = max(0.0, now - self.last_tick_at)
        dt = min(dt, 24 * 3600.0)  # 离开很久也不一次性顶满
        self.last_tick_at = now
        self._rollover(now)
        for ch in CHANNELS:
            self.drives[ch] = clamp(self.drives[ch] + RISE_PER_HOUR[ch] * dt / 3600.0, DRIVE_MIN, DRIVE_MAX)
        self._prune(now)

    # ── 候选 ──────────────────────────────────────────────────────────
    def topic_blocked(self, topic: str, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else float(now)
        key = topic_key(topic)
        if not key:
            return False
        window = float(self.config["topic_repeat_s"])
        for item in self.history:
            if now - float(item.get("at") or 0) <= window and topic_key(item.get("topic") or "") == key:
                return True
        return False

    def candidates(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """返回此刻够格开口的通道，按驱动值排序。"""
        if not self.config.get("enabled", True):
            return []
        now = time.time() if now is None else float(now)
        self._rollover(now)
        if in_quiet_hours(now, self.config["quiet_start"], self.config["quiet_end"], self.tz_offset):
            return []
        if now - self.started_at < float(self.config["first_delay_s"]):
            return []
        if self.count_today >= int(self.config["max_per_day"]):
            return []
        min_gap = float(self.config["min_gap_s"])
        if self.last_fire_at and now - self.last_fire_at < min_gap:
            return []
        threshold = float(self.config["threshold"])
        out = []
        for ch in CHANNELS:
            value = self.drives[ch]
            if value < threshold:
                continue
            out.append(
                {
                    "channel": ch,
                    "label": CHANNEL_LABEL[ch],
                    "drive": round(value, 4),
                    "threshold": threshold,
                    "why": f"{CHANNEL_LABEL[ch]}（{ch} 驱动 {value:.2f} ≥ {threshold:.2f}）",
                }
            )
        out.sort(key=lambda item: item["drive"], reverse=True)
        return out

    # ── 投递 ──────────────────────────────────────────────────────────
    def dispatch(self, channel: str, topic: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """先占次数再开口：模型回合已经花钱，失败也不退。"""
        now = time.time() if now is None else float(now)
        if channel not in CHANNELS:
            return None
        self._rollover(now)
        if self.count_today >= int(self.config["max_per_day"]):
            self.last_skip = {"reason": "quota", "at": now}
            return None
        if self.last_fire_at and now - self.last_fire_at < float(self.config["min_gap_s"]):
            self.last_skip = {"reason": "gap", "at": now}
            return None
        item = {
            "id": f"purpose-{channel}-{int(now)}",
            "channel": channel,
            "topic": str(topic or "")[:120],
            "created_at": now,
            "drive_at_dispatch": round(self.drives[channel], 4),
            "status": "pending",
        }
        self.count_today += 1
        self.last_fire_at = now
        self.drives[channel] = clamp(self.drives[channel] - 0.5, DRIVE_MIN, DRIVE_MAX)
        self.pending.append(item)
        self.history.append({"channel": channel, "topic": item["topic"], "at": now, "status": "pending"})
        return dict(item)

    def resolve(self, item_id: str, accepted: bool, note: str = "", now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """闭环反馈：接受就抬一点驱动，拒绝就压一点；不改变历史事实。"""
        now = time.time() if now is None else float(now)
        target = None
        for item in self.pending:
            if item.get("id") == item_id:
                target = item
                break
        if target is None:
            return None
        ch = str(target.get("channel") or "")
        self.pending.remove(target)
        if ch in CHANNELS:
            delta = 0.08 if accepted else -0.12
            self.drives[ch] = clamp(self.drives[ch] + delta, DRIVE_MIN, DRIVE_MAX)
        for row in self.history:
            if row.get("at") == target.get("created_at") and row.get("channel") == ch and row.get("status") == "pending":
                row["status"] = "accepted" if accepted else "rejected"
                row["note"] = str(note or "")[:160]
                break
        return {"id": item_id, "channel": ch, "accepted": bool(accepted), "drive_after": round(self.drives.get(ch, 0.0), 4)}

    # ── 视图 ──────────────────────────────────────────────────────────
    def status(self) -> Dict[str, Any]:
        now = time.time()
        top = (self.candidates(now) or [{}])[0]
        return {
            "enabled": bool(self.config.get("enabled", True)),
            "day": self.day,
            "count_today": self.count_today,
            "max_per_day": int(self.config["max_per_day"]),
            "quiet": in_quiet_hours(now, self.config["quiet_start"], self.config["quiet_end"], self.tz_offset),
            "drives": {ch: round(v, 3) for ch, v in self.drives.items()},
            "top": top.get("channel", ""),
            "top_label": top.get("label", ""),
            "top_drive": top.get("drive"),
            "pending": len(self.pending),
            "last_fire_at": self.last_fire_at,
            "last_skip": self.last_skip,
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "config": dict(self.config),
            "day": self.day,
            "count_today": self.count_today,
            "last_fire_at": self.last_fire_at,
            "last_tick_at": self.last_tick_at,
            "started_at": self.started_at,
            "drives": dict(self.drives),
            "pending": [dict(x) for x in self.pending],
            "history": [dict(x) for x in self.history][-40:],
            "last_skip": self.last_skip,
        }
