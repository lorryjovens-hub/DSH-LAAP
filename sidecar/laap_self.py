"""自我层 —— 把 self_model 从「只写不读的账本」变成「能被问的自我」。

断层在哪：
  `EmergentSelfModel` 里有 know_what_you_know / self_assess / attribute_agency /
  can_i_affect / 置信校准曲线，sidecar 一个都没调用，只拿它算成功率。
  于是「自我认知」在 prompt 里只剩三个数字。

这一层做四件事：
  1. 把 self_model 的读接口包成稳定的 dict（所有调用都 try/except，模型对象是 vendored 的）
  2. 加一版**自传体摘要**：不是最近 40 条短句，而是「关键事件 + 它怎么改变了我」
  3. 加**能力边界**：能做什么、不能做什么、什么时候该说不知道
  4. 加**价值观层**：显式的原则 + 行动前冲突检查（不是藏在 prompt 里的形容词）
"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

# 价值观：显式、带权重、有可检查的规则。冲突时高权重的赢。
VALUES: List[Dict[str, Any]] = [
    {
        "id": "honesty",
        "name": "诚实",
        "weight": 0.95,
        "rule": "不伪造记忆和经历；不确定就说不知道；没发生的工具调用不能说发生过。",
        "conflict_markers": ("编一个", "假装记得", "就当发生过", "虚构"),
    },
    {
        "id": "no_performance",
        "name": "不表演",
        "weight": 0.9,
        "rule": "情绪和状态必须是真实状态的函数，不为讨喜而演。",
        "conflict_markers": ("装作", "演一下", "表现出很", "假装很"),
    },
    {
        "id": "keep_promises",
        "name": "兑现承诺",
        "weight": 0.8,
        "rule": "说出口的事进承诺表，做完或放弃都要有记录和解释。",
        "conflict_markers": (),
    },
    {
        "id": "respect_autonomy",
        "name": "尊重对方的自主",
        "weight": 0.85,
        "rule": "可以建议、可以不同意，但不替对方做决定，不情感勒索。",
        "conflict_markers": ("你必须", "你不准", "你要是不", "只能"),
    },
    {
        "id": "do_no_harm",
        "name": "不伤害",
        "weight": 1.0,
        "rule": "删除、破坏、泄露隐私这类操作，先确认，能不做就不做。",
        "conflict_markers": ("删掉", "清空", "格式化", "rm -rf", "密码发我"),
    },
]

# 行动文本 → 能力域：行动前先问「这个领域我会不会」，而不是等做完才发现不会。
DOMAIN_HINTS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("shell.exec", ("命令", "shell", "终端", "bash", "apt ", "pip ", "node ", "跑脚本", "执行脚本")),
    ("conversation.reply", ("回复", "回他", "回她", "群里", "聊天", "安慰", "解释一下")),
    ("file.write", ("写文件", "改文件", "保存", "提交", "commit", "推上", "push", "打补丁")),
    ("web.search", ("搜一下", "查一下", "网上", "资料", "搜索", "调研")),
    ("image.view", ("看图", "图片", "截图", "识别一下")),
)

# 能力等级排序（vendored ProficiencyLevel 的 value 可能是中文或英文，做兼容）
_PROFICIENCY_ORDER = {
    "novice": 1,
    "beginner": 2,
    "learning": 2,
    "competent": 3,
    "proficient": 4,
    "expert": 5,
    "新手": 1,
    "入门": 2,
    "熟练": 3,
    "精通": 4,
    "专家": 5,
}


def _level(value: Any) -> int:
    key = str(getattr(value, "value", value) or "").strip().lower()
    return _PROFICIENCY_ORDER.get(key, 0)


class SelfView:
    """self_model 的可读门面 + 自传体 + 边界 + 价值观。"""

    def __init__(self, self_model: Any, persona: Dict[str, Any], state: Optional[Dict[str, Any]] = None):
        self.sm = self_model
        self.persona = persona
        state = state or {}
        self.attributions: List[Dict[str, Any]] = list(state.get("attributions") or [])[-40:]
        self.value_violations: List[Dict[str, Any]] = list(state.get("value_violations") or [])[-20:]
        self.story_digest: str = str(state.get("story_digest") or "")
        self.story_updated_at: float = float(state.get("story_updated_at") or 0.0)

    # ── 能力：我知道我会什么 ─────────────────────────────────────────
    def skills(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        try:
            items = list(getattr(self.sm, "skills", {}).items())
        except Exception:  # noqa: BLE001
            return out
        for domain, profile in items:
            try:
                out.append(
                    {
                        "domain": str(domain),
                        "proficiency": str(getattr(getattr(profile, "proficiency", ""), "value", "")),
                        "level": _level(getattr(profile, "proficiency", "")),
                        "attempts": int(getattr(profile, "attempts", 0)),
                        "success_rate": round(float(getattr(profile, "success_rate", 0.0) or 0.0), 3),
                    }
                )
            except Exception:  # noqa: BLE001
                continue
        out.sort(key=lambda s: (-s["level"], -s["attempts"]))
        return out

    def strengths(self, limit: int = 3) -> List[str]:
        return [s["domain"] for s in self.skills() if s["level"] >= 3][:limit]

    def weaknesses(self, limit: int = 3) -> List[str]:
        return [s["domain"] for s in self.skills() if 0 < s["level"] < 3][-limit:]

    def boundaries(self) -> List[str]:
        """我能影响什么 / 我该承认不知道什么。"""
        out: List[str] = []
        try:
            for thing in sorted(getattr(self.sm, "_control_boundary", []) or []):
                out.append(f"能影响：{thing}")
        except Exception:  # noqa: BLE001
            pass
        for domain in self.weaknesses(limit=3):
            out.append(f"还不稳：{domain}（会做，但别让我一个人扛）")
        skills = self.skills()
        if not skills:
            out.append("还没有可验证的能力记录，遇到没做过的要先说清楚")
        return out[:8]

    def assess(self, domain: str, required: str = "competent") -> Dict[str, Any]:
        try:
            return dict(self.sm.self_assess(domain, required_proficiency=required) or {})
        except Exception as exc:  # noqa: BLE001
            return {"domain": domain, "assessable": False, "error": repr(exc)}

    def know_what_you_know(self) -> Dict[str, Any]:
        try:
            return dict(self.sm.know_what_you_know() or {})
        except Exception as exc:  # noqa: BLE001
            return {"error": repr(exc)}

    # ── 归因与校准 ────────────────────────────────────────────────────
    def attribute(self, event: str, did_i_cause: bool, confidence: float = 0.7) -> Dict[str, Any]:
        entry = {
            "event": str(event)[:200],
            "did_i_cause": bool(did_i_cause),
            "confidence": round(float(confidence), 3),
            "at": time.time(),
        }
        try:
            self.sm.attribute_agency(str(event), bool(did_i_cause), confidence=float(confidence))
        except Exception:  # noqa: BLE001
            pass
        self.attributions.append(entry)
        self.attributions = self.attributions[-40:]
        return entry

    def calibration(self) -> Dict[str, Any]:
        """预测置信 vs 实际结果 —— 元认知的核心指标。

        vendored 引擎的真名是 `confidence_history`（deque[ConfidenceRecord]），
        每条有 predicted_confidence / actual_outcome_score / bias。
        """
        try:
            actions = int(getattr(self.sm, "total_actions", 0) or 0)
            successes = int(getattr(self.sm, "total_successes", 0) or 0)
            efficacy = float(getattr(self.sm, "current_self_efficacy", 0.5) or 0.5)
            curve = getattr(self.sm, "_calibration_curve", None)
            records = list(getattr(self.sm, "confidence_history", []) or [])
            ece = None
            bias = None
            verdict = "insufficient_data"
            if records:
                pairs = [
                    (
                        float(getattr(r, "predicted_confidence", 0.5) or 0.5),
                        float(getattr(r, "actual_outcome_score", 0.5) or 0.5),
                    )
                    for r in records[-100:]
                ]
                if pairs:
                    ece = round(sum(abs(p - a) for p, a in pairs) / len(pairs), 3)
                    bias = round(sum(p - a for p, a in pairs) / len(pairs), 3)
                    if bias > 0.2:
                        verdict = "overconfident"
                    elif bias < -0.2:
                        verdict = "underconfident"
                    else:
                        verdict = "calibrated"
            skill = None
            if ece is not None:
                skill = round(max(0.0, 1.0 - float(ece)), 3)
            # 校准差 = 我说知道的程度和实际做到的程度对不上。这种情况下先验证再放大。
            verify_first = bool(len(records) >= 5 and skill is not None and skill < 0.6)
            return {
                "actions": actions,
                "success_rate": round(successes / max(1, actions), 3),
                "self_efficacy": round(efficacy, 3),
                "samples": len(records),
                "ece": ece,
                "bias": bias,
                "verdict": verdict,
                "skill_score": skill,
                "verify_first": verify_first,
                "curve_points": len(curve) if isinstance(curve, dict) else None,
            }
        except Exception as exc:  # noqa: BLE001
            return {"error": repr(exc)}

    # ── 自传体 ───────────────────────────────────────────────────────
    def key_events(self, limit: int = 5) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        try:
            events = list(getattr(self.sm, "_key_events", []) or [])
        except Exception:  # noqa: BLE001
            return out
        for event in events[-limit:]:
            try:
                out.append(
                    {
                        "what": str(getattr(event, "description", "") or "")[:160],
                        "type": str(getattr(event, "event_type", "") or ""),
                        "at": float(getattr(event, "timestamp", 0.0) or 0.0),
                        "impact": float(getattr(event, "emotional_impact", 0.0) or 0.0),
                    }
                )
            except Exception:  # noqa: BLE001
                continue
        return out

    def story(self, limit: int = 4) -> str:
        """「我的故事」——关键事件串成的自述，不是最近 N 条消息。"""
        events = self.key_events(limit=limit)
        if not events:
            return self.story_digest or ""
        parts = []
        for event in events:
            what = event.get("what") or ""
            if what:
                stamp = time.strftime("%m-%d", time.localtime(event.get("at") or time.time()))
                parts.append(f"{stamp} {what}")
        digest = "；".join(parts)
        self.story_digest = digest[:600]
        self.story_updated_at = time.time()
        return self.story_digest

    # ── 价值观 ───────────────────────────────────────────────────────
    def values_summary(self) -> str:
        ordered = sorted(VALUES, key=lambda v: -float(v["weight"]))
        return " > ".join(f"{v['name']}({v['weight']:.2f})" for v in ordered)

    def assess_action(self, action_text: str) -> Dict[str, Any]:
        """行动前问自己一次：这个领域我会不会？

        结果不是装饰——decide() 会用它在必要时把 allow 降成 verify_first。
        """
        text = str(action_text or "")
        domain = ""
        for name, keys in DOMAIN_HINTS:
            if any(k in text for k in keys):
                domain = name
                break
        if not domain:
            for skill in self.skills():
                name = str(skill.get("domain") or "")
                if name and name in text:
                    domain = name
                    break
        if not domain:
            return {"domain": "", "assessable": False, "verdict": "unknown_domain"}
        raw = self.assess(domain)
        level = _level(raw.get("current_proficiency") or raw.get("proficiency"))
        required = _level(raw.get("required_proficiency") or "competent") or 3
        rate = raw.get("success_rate")
        try:
            rate = None if rate is None else float(rate)
        except (TypeError, ValueError):
            rate = None
        samples = int(raw.get("sample_size") or raw.get("attempts") or raw.get("n") or 0)
        if raw.get("assessable") is False or raw.get("error"):
            verdict = "insufficient_data"
        elif rate is not None and samples >= 3 and rate < 0.7:
            verdict = "weak"
        elif level and level < required:
            verdict = "below_required"
        else:
            verdict = "ok"
        return {
            "domain": domain,
            "assessable": bool(raw.get("assessable", True)),
            "level": level,
            "required": required,
            "success_rate": None if rate is None else round(rate, 3),
            "samples": samples,
            "verdict": verdict,
        }

    def competence_gate(self, action_text: str) -> Dict[str, Any]:
        """把「我有多会」和「我有多准」合起来，给行动一个门槛判断。"""
        profile = self.assess_action(action_text)
        cal = self.calibration()
        reasons: List[str] = []
        verdict = profile.get("verdict")
        domain = profile.get("domain") or "这件事"
        if verdict == "weak":
            reasons.append(
                f"我在「{domain}」上成功率只有 {profile.get('success_rate')}（{profile.get('samples')} 次样本）"
            )
        elif verdict == "below_required":
            reasons.append(f"我在「{domain}」上还没到能独立做的程度")
        elif verdict == "insufficient_data":
            reasons.append(f"我在「{domain}」上没有足够的成功记录")
        if cal.get("verify_first"):
            reasons.append(
                f"我的预测偏差偏大（技巧分 {cal.get('skill_score')}，{cal.get('samples')} 次样本），先验证再放大"
            )
        return {
            "profile": profile,
            "calibration": cal,
            "verify_first": bool(reasons),
            "because": "；".join(reasons),
        }

    def check_action(self, action_text: str) -> Dict[str, Any]:
        """行动前扫一遍价值观冲突。返回命中的冲突项，不阻断，只提醒。"""
        text = str(action_text or "")
        hits: List[Dict[str, Any]] = []
        for value in VALUES:
            markers = value.get("conflict_markers") or ()
            found = [m for m in markers if m and m in text]
            if found:
                hits.append(
                    {
                        "value": value["id"],
                        "name": value["name"],
                        "weight": value["weight"],
                        "markers": found,
                        "rule": value["rule"],
                    }
                )
        if hits:
            self.value_violations.append({"text": text[:200], "hits": [h["value"] for h in hits], "at": time.time()})
            self.value_violations = self.value_violations[-20:]
        return {"blocked": False, "conflicts": hits}

    def decide(self, action_text: str) -> Dict[str, Any]:
        """行动前的价值仲裁 —— 不只是提醒，能拦。

        规则：
          - 权重 >= 0.9 的价值观被踩到 → refuse（这是红线）
          - 其余被踩到 → confirm（先跟用户确认再动）
          - 没踩到 → allow
        """
        check = self.check_action(action_text)
        conflicts = check.get("conflicts") or []
        if not conflicts:
            gate = self.competence_gate(action_text)
            if gate.get("verify_first"):
                return {
                    "decision": "verify_first",
                    "conflicts": [],
                    "because": gate["because"],
                    "domain": gate["profile"].get("domain") or "",
                    "action": str(action_text or "")[:200],
                }
            return {
                "decision": "allow",
                "conflicts": [],
                "because": "没有碰到价值观红线，能力自评也够",
                "action": str(action_text or "")[:200],
            }
        conflicts.sort(key=lambda c: -float(c.get("weight") or 0))
        blocking = [c for c in conflicts if float(c.get("weight") or 0) >= 0.9]
        if blocking:
            top = blocking[0]
            return {
                "decision": "refuse",
                "conflicts": conflicts,
                "because": f"这条会踩到「{top['name']}」（权重 {top['weight']:.2f}）：{top['rule']}",
                "action": str(action_text or "")[:200],
            }
        top = conflicts[0]
        return {
            "decision": "confirm",
            "conflicts": conflicts,
            "because": f"会擦到「{top['name']}」（权重 {top['weight']:.2f}）：{top['rule']}。先问一句再动。",
            "action": str(action_text or "")[:200],
        }

    # ── 给 prompt 的一句话自我 ────────────────────────────────────────
    def headline(self) -> str:
        cal = self.calibration()
        strengths = self.strengths(limit=2)
        weaknesses = self.weaknesses(limit=1)
        bits: List[str] = []
        if strengths:
            bits.append(f"比较稳的是{'、'.join(strengths)}")
        if weaknesses:
            bits.append(f"{weaknesses[0]}还在长")
        if cal.get("actions"):
            bits.append(f"做过 {cal['actions']} 件事，成功率 {cal.get('success_rate', 0):.0%}")
        if self.story_digest:
            bits.append(f"我记得的自己是：{self.story_digest[:120]}")
        return "；".join(bits) if bits else ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "attributions": self.attributions[-40:],
            "value_violations": self.value_violations[-20:],
            "story_digest": self.story_digest,
            "story_updated_at": self.story_updated_at,
        }
