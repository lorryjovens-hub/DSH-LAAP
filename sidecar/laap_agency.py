"""Agency engine v1 — self-authored internal goals and bounded initiative.

Subjective agency here means the kernel itself can: appraise its situation,
generate candidate self-chosen goals, weigh and reject alternatives, adopt a
bounded internal goal when autonomy is deprived, track it through a commitment,
and review/abandon it if it expires. It cannot perform external side effects
without host authorization: self-adopted goals are internal-only and linked to
ordinary drive commitments so only completion (with normal close/verification)
earns the full autonomy reward.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = "laap.agency.v1"
DEFAULT_CONFIG = {
    "adopt_threshold": 0.35,       # autonomy deficit needed for self-adoption
    "cooldown_hours": 6.0,         # between self-adoptions
    "due_hours": 24.0,             # self-goal deadline
    "max_active": 1,
    "allow_external": False,       # never auto-adopt external side effects
}


def independent_success(meta: Any) -> bool:
    """A verified action only counts when the independent verdict says success."""
    return (isinstance(meta, dict) and bool(meta.get("independent"))
            and meta.get("success") is True)


def _goal_id(now: float, count: int) -> str:
    return f"self-{int(now * 1000)}-{count}"


def _clamp(value: Any, low: float = 0.0, high: float = 1.0) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return low


class AgencyEngine:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.error = ""
        self.data: Dict[str, Any] = {
            "schema": SCHEMA, "goals": [], "decisions": [],
            "config": dict(DEFAULT_CONFIG), "last_adopt_at": 0.0,
        }
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return
        if not isinstance(loaded, dict) or loaded.get("schema") != SCHEMA:
            self.error = "unsupported agency schema"
            return
        for key in ("goals", "decisions"):
            if isinstance(loaded.get(key), list):
                self.data[key] = loaded[key]
        if isinstance(loaded.get("config"), dict):
            self.data["config"].update(loaded["config"])
        self.data["last_adopt_at"] = float(loaded.get("last_adopt_at") or 0.0)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"schema": SCHEMA, "updated": round(time.time(), 3),
                       "goals": self.data["goals"][-50:],
                       "decisions": self.data["decisions"][-50:],
                       "config": self.data["config"],
                       "last_adopt_at": self.data["last_adopt_at"]}
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    # ── goal generation ────────────────────────────────────────────────
    def _current(self) -> Optional[Dict[str, Any]]:
        for goal in reversed(self.data["goals"]):
            if goal.get("status") in ("proposed", "active"):
                return goal
        return None

    def consider(self, *, need_deficits: Optional[Dict[str, Any]] = None,
                 open_commitments: Optional[List[Dict[str, Any]]] = None,
                 conflicts: Optional[List[Dict[str, Any]]] = None,
                 pending: str = "", now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        now = float(now if now is not None else time.time())
        self.review(now=now)
        current = self._current()
        if current is not None and current.get("status") == "active":
            return current
        deficits = {str(k): _clamp(v) for k, v in (need_deficits or {}).items()}
        conflicts = conflicts or []
        open_commitments = open_commitments or []
        candidates: List[Dict[str, Any]] = []
        if conflicts:
            candidates.append({
                "kind": "self_audit", "title": "核对未裁决的信念冲突",
                "action": "逐个检查未裁决信念冲突，标记采信/撤回/需向用户确认",
                "why": f"有 {len(conflicts)} 条信念冲突影响事实判断",
                "need": "certainty", "value": round(0.72 + 0.15 * min(1.0, len(conflicts) / 3), 3),
                "risk": "internal",
            })
        if open_commitments:
            item = open_commitments[0]
            text = str(item.get("summary") or item.get("action") or "未完成承诺")[:80]
            candidates.append({
                "kind": "follow_up", "title": "推进自己已作出的承诺",
                "action": f"检查并推进未完成承诺：{text}",
                "why": "承诺尚未兑现", "need": "certainty",
                "value": 0.65, "risk": "internal",
            })
        autonomy_def = deficits.get("autonomy", 0.0)
        # Pick a concrete internal micro-task matched to the strongest deficit.
        other = {k: v for k, v in deficits.items() if k != "autonomy"}
        top_need = max(other, key=other.get) if other else "growth"
        if top_need == "competence" or other.get("competence", 0.0) >= 0.35:
            action = "复盘最近一次失败或自评不稳的领域，写一条可执行改进"
            need = "competence"
        elif top_need == "certainty" or other.get("certainty", 0.0) >= 0.35:
            action = "挑一条缺少独立真值的自报或预测，标记并安排核验"
            need = "certainty"
        elif top_need == "relatedness" or other.get("relatedness", 0.0) >= 0.35:
            action = "准备一条对用户有价值且不打扰的主动提议"
            need = "relatedness"
        else:
            action = "整理一条可复用的记忆或技能笔记，供以后使用"
            need = "growth"
        candidates.append({
            "kind": "self_choice", "title": f"自己选择一个小任务（{need}）",
            "action": action, "why": "自主选择并完成一件小的内在任务",
            "need": need,
            "value": round(0.50 + 0.30 * max(autonomy_def, other.get(top_need, 0.0)), 3),
            "risk": "internal",
        })
        scored = []
        for item in candidates:
            need_gain = deficits.get(str(item.get("need") or ""), 0.0)
            value = float(item.get("value") or 0.5)
            feasibility = 0.8
            score = 0.60 * value + 0.25 * need_gain + 0.10 * feasibility \
                - (0.0 if item.get("risk") == "internal" else 0.3)
            if item.get("kind") == "self_audit":
                score += 0.10  # unresolved contradictory beliefs are integrity-critical
            scored.append((round(score, 4), item))
        scored.sort(key=lambda pair: -pair[0])
        if not scored:
            return None
        chosen_score, chosen = scored[0]
        if current is not None and current.get("status") == "proposed":
            if (current.get("kind") == chosen["kind"]
                    and current.get("title") == chosen["title"]):
                return current
            current["status"] = "replaced"
            current["closed_at"] = round(now, 3)
            current["evidence"] = "new evidence changed ranking"
        goal = {
            "id": _goal_id(now, len(self.data["goals"]) + 1),
            "kind": chosen["kind"], "title": chosen["title"],
            "action": chosen["action"], "why": chosen["why"],
            "need": chosen["need"], "risk": "internal",
            "value": chosen["value"], "score": chosen_score,
            "origin": "self", "status": "proposed",
            "created_at": round(now, 3), "adopted_at": 0.0,
            "due_at": 0.0, "closed_at": 0.0,
            "commitment_id": "", "evidence": "",
            "baseline_conflicts": len(conflicts),
        }
        self.data["goals"].append(goal)
        self.data["goals"] = self.data["goals"][-50:]
        self.data["decisions"].append({
            "ts": round(now, 3), "chosen": goal["id"], "title": chosen["title"],
            "score": chosen_score,
            "alternatives": [
                {"title": item["title"], "score": score,
                 "reason": f"score {score} < chosen {chosen_score}"}
                for score, item in scored[1:]
            ],
            "reason": "max(value*0.6 + need*0.25 + feasibility*0.1); internal-only",
        })
        self.data["decisions"] = self.data["decisions"][-50:]
        self._save()
        return goal

    def should_self_adopt(self, goal: Optional[Dict[str, Any]], *,
                          need_deficits: Optional[Dict[str, Any]] = None,
                          open_commitments: Optional[List[Dict[str, Any]]] = None,
                          now: Optional[float] = None) -> bool:
        now = float(now if now is not None else time.time())
        config = self.data.get("config") or DEFAULT_CONFIG
        if not goal or goal.get("status") != "proposed":
            return False
        if goal.get("risk") != "internal" or config.get("allow_external"):
            return False  # external side effects are never self-adopted
        if self._current() is not None and self._current().get("status") == "active":
            return False
        deficits = need_deficits or {}
        if float(deficits.get("autonomy", 0.0)) < float(config.get("adopt_threshold", 0.35)):
            return False
        if now - float(self.data.get("last_adopt_at") or 0.0) < float(config.get("cooldown_hours", 6)) * 3600:
            return False
        for item in (open_commitments or []):
            if str(item.get("drive")) == "freedom" and item.get("status") == "open":
                return False
        return True

    def adopt(self, goal_id: str, *, commitment_id: str, due: float = 0.0,
              now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        now = float(now if now is not None else time.time())
        goal = next((g for g in self.data["goals"] if g.get("id") == goal_id), None)
        if goal is None:
            return None
        goal["status"] = "active"
        goal["commitment_id"] = str(commitment_id or "")
        goal["adopted_at"] = round(now, 3)
        goal["due_at"] = round(float(due or 0.0), 3)
        self.data["last_adopt_at"] = round(now, 3)
        self._save()
        return goal

    def veto(self, goal_id: str, reason: str = "", now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        now = float(now if now is not None else time.time())
        goal = next((g for g in self.data["goals"] if g.get("id") == goal_id), None)
        if goal is None:
            return None
        goal["status"] = "vetoed"
        goal["closed_at"] = round(now, 3)
        goal["evidence"] = str(reason or "")[:160]
        self._save()
        return goal

    def on_commitment_closed(self, commitment_id: str, outcome: str = "done",
                             note: str = "",
                             evidence: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        goal = next((g for g in self.data["goals"]
                     if g.get("commitment_id") == str(commitment_id or "")
                     and g.get("status") in ("active", "done", "done_unverified")), None)
        if goal is None:
            return None
        now = round(time.time(), 3)
        if outcome == "abandoned":
            goal["status"] = "abandoned"
            verification = {"level": "abandoned", "detail": str(note or outcome)[:200]}
        else:
            ev = evidence if isinstance(evidence, dict) else {}
            level = str(ev.get("level") or "self_report")
            if level not in ("independent", "user_confirmed", "self_report"):
                level = "self_report"
            goal["status"] = "done" if level in ("independent", "user_confirmed") else "done_unverified"
            verification = {"level": level, "detail": str(ev.get("detail") or note or "")[:200],
                            "at": now}
        goal["verification"] = verification
        goal["closed_at"] = round(time.time(), 3)
        goal["evidence"] = str(note or outcome)[:160]
        self._save()
        return goal

    def find_by_commitment(self, commitment_id: str) -> Optional[Dict[str, Any]]:
        return next((g for g in self.data["goals"]
                     if g.get("commitment_id") == str(commitment_id or "")
                     and g.get("status") in ("active", "done", "done_unverified")), None)

    def review(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        now = float(now if now is not None else time.time())
        expired: List[Dict[str, Any]] = []
        changed = False
        for goal in self.data["goals"]:
            if goal.get("status") not in ("proposed", "active"):
                continue
            due = float(goal.get("due_at") or 0.0)
            if goal.get("status") == "active" and due > 0 and now > due:
                goal["status"] = "expired"
                goal["closed_at"] = round(now, 3)
                expired.append(goal)
                changed = True
        if changed:
            self._save()
        return expired

    # ── inspection ─────────────────────────────────────────────────────
    def summary(self, now: Optional[float] = None) -> Dict[str, Any]:
        now = float(now if now is not None else time.time())
        self.review(now=now)
        counts: Dict[str, int] = {}
        for goal in self.data["goals"]:
            status = str(goal.get("status") or "proposed")
            counts[status] = counts.get(status, 0) + 1
        active = next((g for g in reversed(self.data["goals"])
                       if g.get("status") == "active"), None)
        proposed = next((g for g in reversed(self.data["goals"])
                         if g.get("status") == "proposed"), None)
        current = active or proposed
        line = ""
        if active:
            line = (f"我正在自己推进：{active.get('title')}（{str(active.get('action'))[:60]}）；"
                    f"承诺 {active.get('commitment_id') or '—'}")
        elif proposed:
            line = f"我有一个自主提案：{proposed.get('title')}（{str(proposed.get('action'))[:60]}）"
        latest = self.data["goals"][-1] if self.data["goals"] else None
        if not line and latest and latest.get("status") in ("done_unverified", "done", "abandoned", "expired"):
            label = {
                "done": "已独立核验完成", "done_unverified": "完成但未独立核验",
                "abandoned": "已放弃", "expired": "已过期",
            }.get(str(latest.get("status")), str(latest.get("status")))
            line = f"最近自主目标{label}：{latest.get('title')}"
        recent_decisions = self.data["decisions"][-3:]
        return {
            "available": True, "schema": SCHEMA, "goals": len(self.data["goals"]),
            "counts": counts, "current": {
                key: current.get(key) for key in (
                    "id", "kind", "title", "action", "why", "need", "status",
                    "commitment_id", "due_at", "adopted_at")
            } if current else None,
            "line": line, "decisions": len(self.data["decisions"]),
            "recent_decisions": recent_decisions,
            "recent_goals": [
                {"id": g.get("id"), "title": g.get("title"), "status": g.get("status"),
                 "verification": g.get("verification")}
                for g in self.data["goals"][-3:]
            ],
            "config": dict(self.data.get("config") or {}), "error": self.error,
        }
