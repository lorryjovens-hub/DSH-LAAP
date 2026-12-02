"""显著性竞争工作空间（G5）。

原来的"内在内容"是固定顺序拼出来的一串文本：顺序不变、没有竞争、没有被抑制项。
这个模块把注入变成一次**竞争**：

    候选池（需求缺口/承诺到期/内驱意图/工作记忆/身体疼痛/校误差/元认知偏差/离线摘要）
        ↓ 打分 = 基础显著性 × 新近度 × 新颖度 × 具体性
    胜出 top-k（有预算上限）
        ↓
    注入 prompt；落选者记录在 suppressed 里（可审计），短期内不再重复抢位

竞争结果写盘，所以「这一轮为什么注意到这件事」有据可查，而不是拍脑袋。
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

WEIGHTS = {"base": 0.55, "recency": 0.20, "novelty": 0.15, "specificity": 0.10}


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


class SalienceWorkspace:
    """候选竞争 + 抑制。纯标准库，无依赖。"""

    def __init__(self, path: Optional[Path] = None, half_life_s: float = 1800.0):
        self.half_life_s = float(half_life_s)
        self.path = Path(path) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.seen: Dict[str, Dict[str, float]] = {}  # id -> {last, count}
        self.last: Dict[str, Any] = {}
        self._load()

    # ── 持久化 ─────────────────────────────────────────────────────────
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.seen = data.get("seen") or {}
            self.last = data.get("last") or {}
        except Exception:  # noqa: BLE001
            pass

    def save(self) -> None:
        if not self.path:
            return
        try:
            self.path.write_text(
                json.dumps({"seen": self.seen, "last": self.last}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001
            pass

    # ── 竞争 ───────────────────────────────────────────────────────────
    def compete(
        self,
        candidates: List[Dict[str, Any]],
        now: Optional[float] = None,
        top_k: int = 6,
    ) -> Dict[str, Any]:
        now = now or time.time()
        scored: List[Dict[str, Any]] = []
        for index, item in enumerate(candidates or []):
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            cid = str(item.get("id") or f"{item.get('kind') or 'item'}-{index}")
            base = _clamp(float(item.get("base") or 0.3))
            age = float(item.get("age_s") or 0.0)
            recency = math.exp(-max(0.0, age) / self.half_life_s)
            history = self.seen.get(cid) or {}
            count = float(history.get("count") or 0.0)
            if not history or count <= 0:
                novelty = 1.0  # 第一次见到：全新
            else:
                last_seen = float(history.get("last") or 0.0)
                novelty = 1.0 / (1.0 + count) * math.exp(-max(0.0, now - last_seen) / 1200.0)
            specificity = _clamp(len(text) / 120.0)
            score = (
                WEIGHTS["base"] * base
                + WEIGHTS["recency"] * recency
                + WEIGHTS["novelty"] * novelty
                + WEIGHTS["specificity"] * specificity
            )
            scored.append(
                {
                    "id": cid,
                    "kind": str(item.get("kind") or ""),
                    "text": text,
                    "why": str(item.get("why") or ""),
                    "base": round(base, 3),
                    "recency": round(recency, 3),
                    "novelty": round(novelty, 3),
                    "specificity": round(specificity, 3),
                    "salience": round(score, 4),
                }
            )
        scored.sort(key=lambda x: x["salience"], reverse=True)
        winners = scored[: max(1, int(top_k))]
        losers = scored[max(1, int(top_k)) :]
        for winner in winners:
            history = self.seen.setdefault(winner["id"], {"last": 0.0, "count": 0.0})
            history["last"] = now
            history["count"] = float(history.get("count") or 0.0) + 1.0
        margin = None
        if len(winners) >= 1 and len(scored) >= 2:
            margin = round(winners[0]["salience"] - scored[1]["salience"], 4)
        self.last = {
            "at": now,
            "candidates": len(scored),
            "winners": winners,
            "suppressed": losers[:12],
            "margin": margin,
            "budget": int(top_k),
        }
        self.save()
        return self.last

    # ── 读数 ───────────────────────────────────────────────────────────
    def summary(self, limit: int = 4) -> Dict[str, Any]:
        winners = list((self.last or {}).get("winners") or [])
        return {
            "candidates": int((self.last or {}).get("candidates") or 0),
            "budget": int((self.last or {}).get("budget") or 0),
            "margin": (self.last or {}).get("margin"),
            "items": winners[:limit],
            "suppressed_n": len((self.last or {}).get("suppressed") or []),
            "at": (self.last or {}).get("at"),
        }
