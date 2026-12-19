"""预测—核验—修正闭环（G1）。

原来校准是后视镜：reflect 之后记一笔「这轮成功/失败」。这个模块把闭环补全：

    行动前  ──>  predict()   先说出「我预期会怎样、概率多少、为什么」
    行动后  ──>  verify()    用外部真值（laap_eval）比对，算 Brier / 惊讶度
    行动后  ──>  learn()     把误差写回自我模型校准 + 需求回写（由 sidecar 调）

预测**必须**在事前记录：``predict()`` 由 DSH 的 ``tools/pre-execute`` 触发，
``verify()`` 由 ``tools/post-execute``/``tools/result`` 触发。如果没有事前预测，
``verify()`` 会明确返回 ``no_prediction``，而不是事后补一个"预测"。
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# 工具名 → 失败概率先验（仅作为冷启动；跑起来后由历史校准覆盖）
RISK_PRIOR = {
    "bash": 0.35,
    "shell": 0.35,
    "write": 0.2,
    "edit": 0.25,
    "read": 0.1,
    "laap_remember": 0.08,
    "laap_recall": 0.1,
    "danger-full-access": 0.4,
}


def _bucket(p: float) -> int:
    return min(9, max(0, int(p * 10)))


class PredictionLedger:
    """事前预测 + 事后核验 + 校准统计。"""

    MAX_OPEN_AGE = 600.0

    def __init__(self, state_dir: Path):
        self.dir = Path(state_dir) / "predict"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.dir / "ledger.jsonl"
        self.stats_path = self.dir / "stats.json"
        self._open: Dict[str, List[Dict[str, Any]]] = {}
        self.records: List[Dict[str, Any]] = []
        self.stats: Dict[str, Any] = {
            "n": 0,
            "sum_brier": 0.0,
            "sum_abs_error": 0.0,
            "buckets": {},  # "0".."9" -> [n, sum_p, sum_y]
            "sources": {},  # independent / execution_failure / unverified_execution_ok
            "last": [],
        }
        self._load()

    # ── 持久化 ─────────────────────────────────────────────────────────
    def _load(self) -> None:
        try:
            if self.stats_path.exists():
                data = json.loads(self.stats_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in ("n", "sum_brier", "sum_abs_error"):
                        self.stats[key] = data.get(key, self.stats[key])
                    self.stats["buckets"] = data.get("buckets") or {}
                    self.stats["sources"] = data.get("sources") or {}
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.log_path.exists():
                for line in self.log_path.read_text(encoding="utf-8").splitlines()[-300:]:
                    if line.strip():
                        self.records.append(json.loads(line))
        except Exception:  # noqa: BLE001
            self.records = []

    def _save(self) -> None:
        try:
            self.stats["last"] = [
                {k: r.get(k) for k in ("tool", "p", "y", "brier", "at")} for r in self.records[-8:]
            ]
            self.stats_path.write_text(json.dumps(self.stats, ensure_ascii=False), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    # ── 事前 ───────────────────────────────────────────────────────────
    def predict(
        self,
        tool: str,
        args: Any = None,
        capability: str = "",
        prior: Optional[float] = None,
        why: str = "",
    ) -> Dict[str, Any]:
        """记录一次事前预测。prior 优先，其次能力历史先验，最后工具先验。"""
        tool = str(tool or "").strip()
        if not tool:
            return {"ok": False, "reason": "empty_tool"}
        p = prior
        if p is None:
            p = RISK_PRIOR.get(tool)
            if p is None:
                p = 0.75
            else:
                p = 1.0 - float(p)
        p = max(0.05, min(0.95, float(p)))
        record = {
            "id": f"p{int(time.time() * 1000)}",
            "at": time.time(),
            "tool": tool,
            "capability": str(capability or ""),
            "args": self._brief(args),
            "p": round(p, 4),
            "why": str(why or f"{tool} 的冷启动先验"),
        }
        self._open.setdefault(tool, []).append(record)
        self._open[tool] = self._open[tool][-8:]
        self._expire()
        return {"ok": True, **record}

    def _brief(self, args: Any) -> Dict[str, Any]:
        if not isinstance(args, dict):
            return {}
        out: Dict[str, Any] = {}
        for key in ("file_path", "path", "command", "query", "text"):
            if key in args and isinstance(args[key], str):
                out[key] = args[key][:160]
        return out

    def _expire(self) -> None:
        now = time.time()
        for tool in list(self._open):
            kept = [r for r in self._open[tool] if now - float(r["at"]) < self.MAX_OPEN_AGE]
            if kept:
                self._open[tool] = kept
            else:
                self._open.pop(tool, None)

    # ── 事后 ───────────────────────────────────────────────────────────
    def verify(
        self,
        tool: str,
        ok: bool,
        outcome_score: Optional[float] = None,
        source: str = "unspecified",
    ) -> Dict[str, Any]:
        """用真值核验；返回 Brier / 惊讶度 / 校准。没有事前预测就明说没有。"""
        tool = str(tool or "").strip()
        pending = self._open.get(tool) or []
        now = time.time()
        record = None
        while pending:
            candidate = pending.pop()
            if now - float(candidate.get("at") or 0) < self.MAX_OPEN_AGE:
                record = candidate
                break
        if record is None:
            return {"ok": False, "reason": "no_prediction", "tool": tool}
        if outcome_score is None:
            y = 1.0 if ok else 0.0
        else:
            y = max(0.0, min(1.0, float(outcome_score)))
        p = float(record["p"])
        brier = (p - y) ** 2
        surprise = abs(p - y)
        self.stats["n"] = int(self.stats["n"]) + 1
        self.stats["sum_brier"] = float(self.stats["sum_brier"]) + brier
        self.stats["sum_abs_error"] = float(self.stats["sum_abs_error"]) + surprise
        source = str(source or "unspecified")
        sources = self.stats.setdefault("sources", {})
        sources[source] = int(sources.get(source, 0)) + 1
        bucket = str(_bucket(p))
        entry = self.stats["buckets"].setdefault(bucket, [0, 0.0, 0.0])
        entry[0] += 1
        entry[1] += p
        entry[2] += y
        verified = {
            "at": now,
            "tool": tool,
            "capability": record.get("capability"),
            "p": p,
            "y": round(y, 4),
            "brier": round(brier, 4),
            "surprise": round(surprise, 4),
            "why": record.get("why"),
            "id": record.get("id"),
            "source": source,
        }
        self.records = (self.records + [verified])[-300:]
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(verified, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            pass
        self._save()
        n = int(self.stats["n"])
        return {
            "ok": True,
            "brier": round(brier, 4),
            "surprise": round(surprise, 4),
            "predicted": p,
            "actual": round(y, 4),
            "mean_brier": round(float(self.stats["sum_brier"]) / max(1, n), 4),
            "mean_abs_error": round(float(self.stats["sum_abs_error"]) / max(1, n), 4),
            "n": n,
            "source": source,
        }

    # ── 读数 ───────────────────────────────────────────────────────────
    def stats_view(self) -> Dict[str, Any]:
        n = int(self.stats.get("n") or 0)
        buckets: List[Dict[str, Any]] = []
        for key in sorted((self.stats.get("buckets") or {}), key=lambda x: int(x)):
            count, sum_p, sum_y = self.stats["buckets"][key]
            if not count:
                continue
            buckets.append(
                {
                    "range": f"{int(key) * 10}-{int(key) * 10 + 10}%",
                    "n": int(count),
                    "mean_p": round(sum_p / count, 3),
                    "actual": round(sum_y / count, 3),
                }
            )
        sharp = None
        if n >= 5:
            sharp = round(max(0.0, 1.0 - float(self.stats["sum_brier"]) / max(1, n) / 0.25), 3)
        return {
            "n": n,
            "mean_brier": round(float(self.stats.get("sum_brier") or 0) / max(1, n), 4) if n else None,
            "mean_abs_error": round(float(self.stats.get("sum_abs_error") or 0) / max(1, n), 4)
            if n
            else None,
            "skill": sharp,
            "buckets": buckets,
            "sources": dict(self.stats.get("sources") or {}),
            "recent": self.records[-5:],
            "pending": sum(len(v) for v in self._open.values()),
        }
