"""LAAP 内核旁路层：P0 观察 + P1 身份/承诺接管（还不接管状态源）。

P0（已落地）：每条感知让内核独立跑一遍，影子写 ``<state_dir>/kernel/shadow.jsonl``。

P1（本文件新增，仍然只写内核、不回写 sidecar）：

* **身份绑定**：内核的 ``agent_id`` 由 sidecar 的身份锚指纹派生
  （``lf-<sha256(anchor_fp)[:16]>``），跨机器、跨重启稳定；映射落
  ``kernel/identity_map.json``。人格和身份从此不再由 prompt 决定。
* **承诺镜像**：sidecar 的 ``commit`` / ``close`` 同步成内核目标事件
  （``GOAL_CREATE`` / ``GOAL_UPDATE``），落 ``kernel/commitments.json``。
  这样"我说过要做"有事件级证据，而不是一段文字。
* **需求语义映射**：sidecar 的需求是"满足度"，内核是"匮乏强度"，
  两者方向相反；``intensity_from_satisfaction`` 给出唯一转换口径，
  P2 接管时直接用。

P2（本文件新增：内驱闭环，仍然旁路，但开始写内核状态）：

* **需求写入** ``sync_needs``：把 sidecar 的满足度按 P1 口径换成匮乏强度，
  经内核的唯一转移门 ``TransitionEngine.apply`` 写进 ``state.vector.*_need``
  （``OBSERVE`` 事件，payload ``kind=need_sync``）。不直接改 state。
* **目标自生成** ``propose_from_drive``：内驱 → 内核 ``propose_goal(source="internal",
  layer=2)``，产生 L2 探索目标；目标 id 落 ``kernel/exploration.jsonl``（只增审计，
  与 ``commitments.json`` 的 L1/L2 承诺分开）。构造 runtime 时传入
  ``KernelPolicy(autonomy_level="supervised", allow_exploration=True)``；
  已存在的内核以日志里的 policy 为准，有 ``LAAP_OWNER_GRANT`` 时升级，没有就只警告。
* **误差回写** ``on_observe``：一次行动结果作为 ``OBSERVE`` / ``ERROR`` 喂回内核，
  走内核自己的 ``psi.update`` / ``predictor.learn`` / ``self_model.update``，
  累积 self_model 校准与世界模型，返回更新后的 self_model 摘要。

不改 sidecar 的任何状态；内核异常只记日志、返回 ``{"ok": False, ...}``，绝不抛给调用方。
开关：``LAAP_KERNEL_SHADOW=0`` 关闭。
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

LOG_PREFIX = "[laap-kernel-shadow]"

VENDOR_DIR = Path(__file__).resolve().parent.parent / "vendor"

# sidecar 的五个需求（满足度）↔ 内核的五个匮乏强度
NEEDS = ("certainty", "relatedness", "competence", "growth", "autonomy")


def log(*parts: Any) -> None:
    print(LOG_PREFIX, *parts, file=sys.stderr, flush=True)


def _tail_lines(path: Path, limit: int = 200) -> list:
    if not path.is_file():
        return []
    try:
        with path.open("r", encoding="utf8") as handle:
            return [line for line in handle.readlines()[-limit:] if line.strip()]
    except Exception:  # noqa: BLE001
        return []


def intensity_from_satisfaction(current: float, setpoint: float) -> float:
    """把 sidecar 的"满足度"换成内核的"匮乏强度"。

    满足度到设定点之前都算"饿"：低于设定点越多，强度越高；达到或超过设定点为 0。
    内核的 need 是强度（0 = 不饿，1 = 饿透），sidecar 的 need 是满足度（1 = 很满足）。
    """
    try:
        sp = max(0.05, float(setpoint or 0.5))
        cur = float(current or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return round(max(0.0, min(1.0, (sp - cur) / sp)), 4)


def map_needs(needs: Dict[str, float], setpoints: Optional[Dict[str, float]] = None) -> Dict[str, float]:
    """sidecar needs（满足度）→ 内核 needs（强度），按统一口径。"""
    setpoints = setpoints or {}
    out = {}
    for name in NEEDS:
        if name in needs:
            out[name] = intensity_from_satisfaction(needs.get(name, 0.0), setpoints.get(name, 0.5))
    return out


def kernel_need_fields() -> Dict[str, str]:
    """sidecar need 名 → 内核 ``StateVector`` 字段名。

    以内核的 ``NEED_FIELDS`` 为单一事实源；vendor 不可用时退回同值常量。
    ``autonomy`` 不在里面：内核的 ``autonomy`` 是"自主动作占比"，不是满足度。
    """
    fallback = {
        "certainty": "certainty_need",
        "competence": "competence_need",
        "relatedness": "relatedness_need",
        "growth": "growth_need",
    }
    try:
        from laap_kernel.agi.kernel.state import NEED_FIELDS  # noqa: PLC0415

        fields = {name: field for name, field in NEED_FIELDS.items() if name in fallback}
        return fields or fallback
    except Exception:  # noqa: BLE001
        return fallback


def _clamp01(value: Any, default: float = 0.5) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


class KernelShadow:
    """一路旁路内核：同一段感知、同一份身份、同一组承诺。"""

    def __init__(self, state_root: Path, name: str = "laap-lifeform", anchor_fingerprint: str = "") -> None:
        self.state_root = Path(state_root)
        self.kernel_root = self.state_root / "kernel"
        self.state_dir = self.kernel_root / "state"
        self.shadow_path = self.kernel_root / "shadow.jsonl"
        self.latest_path = self.kernel_root / "shadow_latest.json"
        self.map_path = self.kernel_root / "identity_map.json"
        self.commitments_path = self.kernel_root / "commitments.json"
        self.exploration_path = self.kernel_root / "exploration.jsonl"
        self.name = name
        self.anchor_fingerprint = str(anchor_fingerprint or "").strip()
        # 身份由 sidecar 的锚派生：换模型、换机器、清上下文都不改这个 id
        if self.anchor_fingerprint:
            digest = hashlib.sha256(self.anchor_fingerprint.encode("utf8")).hexdigest()[:16]
            self.agent_id = f"lf-{digest}"
        else:
            digest = hashlib.sha256(f"{name}".encode("utf8")).hexdigest()[:16]
            self.agent_id = f"lf-{digest}"
        self._runtime: Any = None
        self._disabled = os.environ.get("LAAP_KERNEL_SHADOW", "1").strip() == "0"
        self._failures = 0
        if str(VENDOR_DIR) not in sys.path:
            sys.path.insert(0, str(VENDOR_DIR))

    # ── json helpers ───────────────────────────────────────────────────
    def _load_json(self, path: Path, default: Any) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf8"))
        except Exception:  # noqa: BLE001
            return default

    def _write_json(self, path: Path, payload: Any) -> None:
        self.kernel_root.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf8")
        os.replace(tmp, path)

    # ── runtime ────────────────────────────────────────────────────────
    def _runtime_or_none(self) -> Any:
        if self._disabled or self._failures > 5:
            return None
        if self._runtime is not None:
            return self._runtime
        try:
            from laap_kernel.agi.runtime import LAAPRuntime  # noqa: PLC0415

            self.state_dir.mkdir(parents=True, exist_ok=True)
            self._runtime = LAAPRuntime(
                name=self.name,
                agent_id=self.agent_id,
                state_dir=str(self.state_dir),
                policy=self._kernel_policy(),
            )
            self._record_identity()
            self._ensure_exploration_policy()
            log("kernel opened:", self.agent_id, self.state_dir)
        except Exception as exc:  # noqa: BLE001
            self._failures += 1
            log("kernel open failed:", repr(exc))
            return None
        return self._runtime

    @staticmethod
    def _kernel_policy() -> Any:
        """后台内核的治理参数：允许 supervised 自主下的 L2 探索（只生成，不擅自行动）。

        ``KernelPolicy`` 的所有字段在构造时校验；这里只改 autonomy 两项，其他保持默认。
        新内核用这份 policy 写 genesis；已存在的内核以日志里的 policy 为准。
        """
        try:
            from laap_kernel.agi.governance.permissions import KernelPolicy  # noqa: PLC0415

            return KernelPolicy(autonomy_level="supervised", allow_exploration=True)
        except Exception:  # noqa: BLE001
            return None

    def _ensure_exploration_policy(self) -> None:
        """已存在的内核以日志 policy 为准：有 owner grant 时才升级，没有就只记日志。

        没有 grant 时不能改 policy（``POLICY_CHANGE`` 需要 owner 授权，fail-closed），
        但 ``autonomy_level`` 默认就是 supervised，所以 ``propose_goal(source="internal")``
        仍然可用；只是 L2 目标不能未经确认就行动——这正是想要的行为。
        """
        runtime = self._runtime
        if runtime is None:
            return
        try:
            policy = runtime.kernel.safety.policy
            if policy.autonomy_level != "none" and bool(policy.allow_exploration):
                return
            grant = str(os.environ.get("LAAP_OWNER_GRANT", "") or "").strip()
            if not grant:
                log(
                    "kernel policy kept from log:",
                    f"autonomy_level={policy.autonomy_level}",
                    f"allow_exploration={bool(policy.allow_exploration)}",
                )
                return
            runtime.kernel.change_policy(
                {"autonomy_level": "supervised", "allow_exploration": True},
                grant=grant,
                reason="P2 内驱闭环：允许 internal/L2 探索目标",
            )
            log("kernel policy upgraded for exploration")
        except Exception as exc:  # noqa: BLE001
            log("kernel policy upgrade skipped:", repr(exc))

    def _record_identity(self) -> None:
        mapping = self._load_json(self.map_path, {})
        try:
            describe = self._runtime.describe().splitlines()
            kernel_line = describe[0] if describe else ""
            identity_line = describe[1] if len(describe) > 1 else ""
        except Exception:  # noqa: BLE001
            kernel_line = identity_line = ""
        mapping.update(
            {
                "sidecar_anchor_fingerprint": self.anchor_fingerprint,
                "kernel_agent_id": self.agent_id,
                "kernel_describe": kernel_line,
                "kernel_identity": identity_line,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
        )
        self._write_json(self.map_path, mapping)

    # ── shadow perceive ────────────────────────────────────────────────
    def on_perceive(
        self,
        text: str,
        role: str = "user",
        *,
        turns: int = 0,
        needs: Optional[Dict[str, float]] = None,
        setpoints: Optional[Dict[str, float]] = None,
    ) -> Optional[Dict[str, Any]]:
        runtime = self._runtime_or_none()
        if runtime is None or not str(text or "").strip():
            return None
        try:
            report = runtime.process(str(text), source=role)
            state = runtime.state
            kernel_needs = map_needs(needs or {}, setpoints or {})
            snap = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "turns": turns,
                "role": role,
                "text": str(text)[:120],
                "identity": {
                    "kernel_agent_id": self.agent_id,
                    "sidecar_anchor_fingerprint": self.anchor_fingerprint,
                },
                "kernel": {
                    "describe": runtime.describe().splitlines()[:6],
                    "vector": {k: round(float(v), 4) for k, v in state.vector.to_dict().items()},
                    "goals": len(state.goals or {}),
                    "open_goals": len(runtime.kernel.open_goals()),
                    "active_goal": state.active_goal_id,
                    "events": state.state_version,
                    "run": {
                        "steps": report.get("steps"),
                        "actions": report.get("actions"),
                        "succeeded": report.get("succeeded"),
                        "failed": report.get("failed"),
                        "completed": report.get("completed"),
                        "status": report.get("status"),
                    },
                },
                # 语义对照：sidecar 满足度 / 内核强度 / 差异（P2 接管前先看差多少）
                "needs_bridge": {
                    "sidecar_satisfaction": {k: round(float(v), 4) for k, v in (needs or {}).items()},
                    "kernel_intensity": kernel_needs,
                    "diff": {
                        k: round(kernel_needs.get(k, 0.0) - float((needs or {}).get(k, 0.0)), 4) for k in kernel_needs
                    },
                },
            }
            self._append(snap)
            return snap
        except Exception as exc:  # noqa: BLE001
            self._failures += 1
            log("kernel perceive failed:", repr(exc))
            return None

    # ── drive loop（P2：需求 → 目标 → 误差）────────────────────────────
    def sync_needs(
        self,
        needs: Dict[str, float],
        setpoints: Optional[Dict[str, float]] = None,
    ) -> Dict[str, Any]:
        """把 sidecar 的满足度写进内核 ``state.vector.*_need``（P2 需求写入）。

        口径：``map_needs``（满足度 → 匮乏强度），只写内核真的有的字段
        （``certainty`` / ``competence`` / ``relatedness`` / ``growth``；内核的
        ``autonomy`` 是"自主动作占比"，语义不同，跳过）。写入走内核唯一的转移门
        ``TransitionEngine.apply``（``OBSERVE`` 事件，payload ``kind="need_sync"``，
        actor ``world``），绝不直接改 state。

        参数
        ----
        needs: sidecar 的满足度，如 ``{"certainty": 0.4, "relatedness": 0.3}``；缺的跳过。
        setpoints: 每个需求的设定点，缺省 0.5。

        返回（永不抛，内核异常只记日志）
        --------------------------------
        ``{"ok": bool, "applied": {need: intensity}, "kernel_intensity": {...},
        "vector": {field: float}, "seq": int, "error": str}``
        """
        runtime = self._runtime_or_none()
        empty = {"ok": False, "applied": {}, "kernel_intensity": {}, "vector": {}, "seq": 0, "error": ""}
        if runtime is None:
            return {**empty, "error": "kernel unavailable"}
        try:
            from laap_kernel.agi.kernel.contracts import StateDelta  # noqa: PLC0415
            from laap_kernel.agi.kernel.events import CognitiveEvent, EventType  # noqa: PLC0415

            intensity = map_needs(needs or {}, setpoints or {})
            fields = {name: field for name, field in kernel_need_fields().items() if name in intensity}
            if not fields:
                return {**empty, "error": "no mappable need"}
            kernel = runtime.kernel
            event = CognitiveEvent(
                EventType.OBSERVE,
                {
                    "kind": "need_sync",
                    "source": "sidecar",
                    "needs": dict(intensity),
                },
                actor="world",
            )

            def mutate(working: Any, context: Any) -> Any:
                for name, field_name in fields.items():
                    working.vector.set(field_name, float(intensity[name]))
                return StateDelta(
                    summary="need sync: " + ", ".join(f"{name}={intensity[name]:.3f}" for name in fields),
                    evidence={"kind": "need_sync", "needs": dict(intensity)},
                )

            record = kernel.engine.apply(event, mutate, actor="world")
            vector = runtime.state.vector.to_dict()
            applied = {name: round(float(intensity[name]), 4) for name in fields}
            return {
                "ok": True,
                "applied": applied,
                "kernel_intensity": {k: round(float(v), 4) for k, v in intensity.items()},
                "vector": {field: round(float(vector[field]), 6) for field in fields.values()},
                "seq": int(record.seq),
                "error": "",
            }
        except Exception as exc:  # noqa: BLE001
            self._failures += 1
            log("kernel sync_needs failed:", repr(exc))
            return {**empty, "error": f"{type(exc).__name__}: {exc}"}

    def propose_from_drive(self, drive: str, why: str = "", summary: str = "") -> Dict[str, Any]:
        """内驱 → 内核 L2 探索目标（P2 目标自生成）。

        ``drive`` 给出是哪一个需求在推（如 ``"growth"`` / ``"curiosity"``），``why``
        是一句理由，``summary`` 是给内核看的目标描述（缺省用 why，再缺省用 drive）。
        目标以 ``propose_goal(source="internal", layer=2)`` 生成：这是内核自己的目标，
        不是用户交办；``autonomy_level`` 为 ``"none"`` 时内核会拒绝，这里提前返回失败
        而不是抛。goal_id 落 ``kernel/exploration.jsonl``（只增审计，与承诺账本分开）。

        返回（永不抛）
        ------------
        ``{"ok": bool, "goal_id": str, "layer": 2, "source": "internal",
        "description": str, "drive": str, "why": str, "reused": bool,
        "policy": {"autonomy_level": str, "allow_exploration": bool},
        "seq": int, "error": str}``
        """
        runtime = self._runtime_or_none()
        empty = {
            "ok": False,
            "goal_id": "",
            "layer": 2,
            "source": "internal",
            "description": "",
            "drive": str(drive or ""),
            "why": str(why or ""),
            "reused": False,
            "policy": {},
            "seq": 0,
            "error": "",
        }
        if runtime is None:
            return {**empty, "error": "kernel unavailable"}
        try:
            kernel = runtime.kernel
            policy = kernel.safety.policy
            policy_view = {
                "autonomy_level": str(policy.autonomy_level),
                "allow_exploration": bool(policy.allow_exploration),
            }
            if policy.autonomy_level == "none":
                return {**empty, "policy": policy_view, "error": "autonomy_level=none 禁止内部目标"}
            description = str(summary or why or drive or "").strip()[:200]
            if not description:
                return {**empty, "policy": policy_view, "error": "empty drive summary"}
            wanted = " ".join(description.split())
            reused = any(
                " ".join(str(goal.get("description", "")).split()) == wanted for goal in kernel.open_goals()
            )
            goal = kernel.propose_goal(
                description,
                source="internal",
                priority=0.55,
                layer=2,
                owner="kernel",
            )
            record = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "drive": str(drive or "")[:64],
                "why": str(why or "")[:200],
                "summary": description,
                "goal_id": goal.goal_id,
                "layer": int(goal.layer if goal.layer is not None else 2),
                "source": goal.source,
                "priority": round(float(goal.priority), 4),
                "reused": bool(reused),
                "policy": policy_view,
            }
            self._append_exploration(record)
            return {
                **empty,
                "ok": True,
                "goal_id": goal.goal_id,
                "description": description,
                "reused": bool(reused),
                "policy": policy_view,
                "seq": int(getattr(kernel.store, "last_seq", 0) or 0),
            }
        except Exception as exc:  # noqa: BLE001
            self._failures += 1
            log("kernel propose_from_drive failed:", repr(exc))
            return {**empty, "error": f"{type(exc).__name__}: {exc}"}

    def on_observe(
        self,
        outcome: Any = None,
        predicted: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """一次行动结果喂回内核，让 self_model / world_state 累积（P2 误差回写）。

        ``outcome`` 可以是 bool（成功与否），也可以是字典：
        ``{"success": bool, "capability": str, "error": float,
        "effects": {name: number}, "social": bool}``。``predicted`` 是行动前的预期，
        可以是成功概率（float）或 ``{"confidence": float}``；不给就用内核
        self_model 对当前能力的历史估计当预期。

        内核收到 ``OBSERVE``（成功）或 ``ERROR``（失败）事件，在同一个转移里跑
        ``psi.update``（需求/情绪更新）、``predictor.learn``（世界模型）、
        ``self_model.record_prediction`` + ``update``（校准与技能后验），
        然后返回更新后的摘要。

        返回（永不抛）
        ------------
        ``{"ok": bool, "capability": str, "success": bool, "error_score": float,
        "predicted": float, "self_model": {"skill": {...}, "calibration": {...},
        "self_presence": float}, "world": {"samples": int, ...}, "seq": int,
        "error": str}``
        """
        runtime = self._runtime_or_none()
        empty = {
            "ok": False,
            "capability": "",
            "success": False,
            "error_score": 0.0,
            "predicted": 0.5,
            "self_model": {},
            "world": {},
            "seq": 0,
            "error": "",
        }
        if runtime is None:
            return {**empty, "error": "kernel unavailable"}
        try:
            from laap_kernel.agi.kernel.contracts import StateDelta  # noqa: PLC0415
            from laap_kernel.agi.kernel.events import CognitiveEvent, EventType  # noqa: PLC0415

            data = dict(outcome) if isinstance(outcome, dict) else {"success": bool(outcome)}
            success = bool(data.get("success", data.get("ok", False)))
            capability = str(data.get("capability") or data.get("name") or "laap_action")[:64]
            effects = data.get("effects") or data.get("data") or {}
            effects = dict(effects) if isinstance(effects, dict) else {}
            social = bool(data.get("social", False))
            kernel = runtime.kernel
            state = runtime.state
            if isinstance(predicted, dict):
                stated = _clamp01(predicted.get("confidence", predicted.get("success", 0.5)))
            elif predicted is not None:
                stated = _clamp01(predicted)
            else:
                stated = _clamp01(kernel.self_model.predict_success(state, capability))
            raw_error = data.get("prediction_error")
            if raw_error is None:
                raw_error = data.get("error")
            if isinstance(raw_error, (int, float)) and not isinstance(raw_error, bool):
                error_score = _clamp01(raw_error)
            elif predicted is not None:
                error_score = _clamp01(abs(stated - (1.0 if success else 0.0)))
            else:
                error_score = 0.0 if success else 1.0
            now = time.time()
            event = CognitiveEvent(
                EventType.OBSERVE if success else EventType.ERROR,
                {
                    "kind": "outcome_observation",
                    "capability": capability,
                    "success": success,
                    "error": round(float(error_score), 6),
                    "source": "sidecar",
                },
                actor="kernel",
                timestamp=now,
            )

            def mutate(working: Any, context: Any) -> Any:
                kernel.psi.update(working, prediction_error=error_score, success=success, social=social)
                kernel.predictor.learn(working, capability, success, error_score, effects)
                working.vector.world_confidence = float(
                    working.world_state.get("model", {}).get("confidence", working.vector.world_confidence)
                )
                kernel.self_model.record_prediction(working, stated, success)
                kernel.self_model.update(
                    working,
                    capability,
                    success,
                    predicted=stated,
                    error=error_score,
                    now=now,
                )
                working.vector.self_presence = kernel.self_model.presence(working)
                return StateDelta(
                    summary=f"observe {capability}: {'success' if success else 'failure'} (error {error_score:.3f})",
                    evidence={
                        "kind": "outcome_observation",
                        "capability": capability,
                        "success": success,
                        "error": round(float(error_score), 6),
                    },
                )

            record = kernel.engine.apply(event, mutate, actor="kernel")
            state = runtime.state
            skill = kernel.self_model.skills(state).get(capability)
            calibration = kernel.self_model.calibration(state)
            world = kernel.predictor.stats(state, capability)
            return {
                **empty,
                "ok": True,
                "capability": capability,
                "success": success,
                "error_score": round(float(error_score), 6),
                "predicted": round(float(stated), 6),
                "self_model": {
                    "skill": skill.to_dict() if skill is not None else {},
                    "calibration": calibration,
                    "self_presence": round(float(state.vector.self_presence), 6),
                },
                "world": {
                    "samples": int(world.get("samples", 0)),
                    "successes": int(world.get("successes", 0)),
                    "success_rate": float(world.get("success_rate", 0.0)),
                    "mean_error": float(world.get("mean_error", 1.0)),
                },
                "seq": int(record.seq),
            }
        except Exception as exc:  # noqa: BLE001
            self._failures += 1
            log("kernel on_observe failed:", repr(exc))
            return {**empty, "error": f"{type(exc).__name__}: {exc}"}

    # ── commitment mirror（P1）────────────────────────────────────────
    def close_exploration(self, goal_id: str, note: str = "") -> Dict[str, Any]:
        """结掉一个由内驱冒出来的 L2 探索目标（说出口/放弃时调用）。永不抛。"""
        runtime = self._runtime_or_none()
        if runtime is None:
            return {"ok": False, "error": "kernel unavailable"}
        if not str(goal_id or "").strip():
            return {"ok": False, "error": "no goal_id"}
        try:
            goal = (runtime.state.goals or {}).get(goal_id)
            if not goal:
                return {"ok": False, "error": "unknown goal", "goal_id": goal_id}
            if goal.get("status") in ("completed", "dropped"):
                return {"ok": True, "goal_id": goal_id, "status": goal["status"], "already_closed": True}
            record = self._complete_goal(runtime, goal_id, note)
            return {"ok": True, "goal_id": goal_id, "status": "completed", "seq": record.get("seq")}
        except Exception as exc:  # noqa: BLE001
            self._failures += 1
            log("kernel close_exploration failed:", repr(exc))
            return {"ok": False, "goal_id": goal_id, "error": f"{type(exc).__name__}: {exc}"}

    def on_commit(self, commitment_id: str, summary: str = "", drive: str = "") -> Optional[Dict[str, Any]]:
        runtime = self._runtime_or_none()
        if runtime is None:
            return None
        description = (summary or drive or "一个承诺").strip()[:200]
        try:
            goal = runtime.kernel.propose_goal(description, source="external", owner="user", priority=0.6)
            mapping = self._load_json(self.commitments_path, {})
            mapping[str(commitment_id)] = {
                "kernel_goal_id": goal.goal_id,
                "description": description,
                "source": "external",
                "status": "committed",
                "committed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
            self._write_json(self.commitments_path, mapping)
            self._append_event("commit", {"commitment_id": commitment_id, "goal_id": goal.goal_id, "text": description})
            return {"commitment_id": commitment_id, "kernel_goal_id": goal.goal_id}
        except Exception as exc:  # noqa: BLE001
            self._failures += 1
            log("kernel commit failed:", repr(exc))
            return None

    def on_close(self, commitment_id: str, outcome: str = "done", note: str = "") -> Optional[Dict[str, Any]]:
        runtime = self._runtime_or_none()
        if runtime is None:
            return None
        mapping = self._load_json(self.commitments_path, {})
        entry = mapping.get(str(commitment_id))
        if not entry:
            return None
        if entry.get("status") in ("completed", "dropped"):
            return {"commitment_id": commitment_id, "kernel_goal_id": entry.get("kernel_goal_id"), "status": entry["status"], "already_closed": True}
        goal_id = entry.get("kernel_goal_id")
        try:
            if outcome == "done":
                record = self._complete_goal(runtime, goal_id, note)
                entry["status"] = "completed"
            else:
                runtime.kernel.set_goal_status(goal_id, "dropped", reason=str(note or "abandoned")[:200])
                entry["status"] = "dropped"
                record = {}
            entry["closed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            entry["outcome"] = outcome
            entry["note"] = str(note or "")[:200]
            self._write_json(self.commitments_path, mapping)
            self._append_event(
                "close",
                {"commitment_id": commitment_id, "goal_id": goal_id, "outcome": outcome, "note": str(note or "")[:120]},
            )
            return {"commitment_id": commitment_id, "kernel_goal_id": goal_id, "status": entry["status"], "seq": record.get("seq")}
        except Exception as exc:  # noqa: BLE001
            self._failures += 1
            log("kernel close failed:", repr(exc))
            return None

    @staticmethod
    def _complete_goal(runtime: Any, goal_id: str, note: str) -> Dict[str, Any]:
        """把内核目标标成 completed（vendored 内核只有循环内完成路径，这里补一条外部通道）。"""
        from laap_kernel.agi.kernel.contracts import StateDelta  # noqa: PLC0415
        from laap_kernel.agi.kernel.events import CognitiveEvent, EventType  # noqa: PLC0415

        kernel = runtime.kernel
        now = time.time()
        event = CognitiveEvent(
            EventType.GOAL_UPDATE,
            {"goal_id": goal_id, "status": "completed", "reason": str(note or "")[:200]},
            actor="user",
            timestamp=now,
        )

        def mutate(working: Any, context: Any) -> StateDelta:
            kernel.goals.complete(working, goal_id, now, summary=str(note or "")[:200])
            return StateDelta(
                summary=f"goal {goal_id} -> completed",
                evidence={"goal_id": goal_id, "status": "completed"},
            )

        record = kernel.engine.apply(event, mutate, actor="user")
        return {"seq": record.seq}

    def goal_ledger(self) -> Dict[str, Any]:
        runtime = self._runtime_or_none()
        mapping = self._load_json(self.commitments_path, {})
        if runtime is None:
            return {"commitments": mapping, "open_goals": []}
        goals = runtime.kernel.open_goals()
        return {
            "commitments": mapping,
            "open_goals": [
                {"goal_id": g.get("goal_id"), "description": g.get("description"), "status": g.get("status")} for g in goals
            ],
        }

    # ── audit ──────────────────────────────────────────────────────────
    def _append_exploration(self, record: Dict[str, Any]) -> None:
        """内驱目标审计：只增，一行一个 L2 探索目标（与承诺账本分开）。"""
        self.kernel_root.mkdir(parents=True, exist_ok=True)
        with self.exploration_path.open("a", encoding="utf8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _append_event(self, kind: str, payload: Dict[str, Any]) -> None:
        self.kernel_root.mkdir(parents=True, exist_ok=True)
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": kind, **payload}
        with (self.kernel_root / "commitments.jsonl").open("a", encoding="utf8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _append(self, snap: Dict[str, Any]) -> None:
        self.kernel_root.mkdir(parents=True, exist_ok=True)
        with self.shadow_path.open("a", encoding="utf8") as handle:
            handle.write(json.dumps(snap, ensure_ascii=False) + "\n")
        with self.latest_path.open("w", encoding="utf8") as handle:
            json.dump(snap, handle, ensure_ascii=False, indent=2)

    # ── read-side helpers ──────────────────────────────────────────────
    def summary(self, limit: int = 3) -> Dict[str, Any]:
        lines = _tail_lines(self.shadow_path, limit=limit)
        items = []
        for line in lines:
            try:
                items.append(json.loads(line))
            except Exception:  # noqa: BLE001
                continue
        explored = []
        for line in _tail_lines(self.exploration_path, limit=max(limit, 1)):
            try:
                explored.append(json.loads(line))
            except Exception:  # noqa: BLE001
                continue
        return {
            "enabled": not self._disabled,
            "kernel_agent_id": self.agent_id,
            "state_dir": str(self.state_dir),
            "failures": self._failures,
            "turns_seen": len(_tail_lines(self.shadow_path, limit=10_000)),
            "last": items[-1] if items else None,
            "identity_map": self._load_json(self.map_path, {}),
            "commitments": self._load_json(self.commitments_path, {}),
            # P2：内驱目标审计（只增）与最后一次的 policy 视图
            "exploration": {
                "count": len(_tail_lines(self.exploration_path, limit=10_000)),
                "last": explored[-1] if explored else None,
            },
            "policy": (explored[-1].get("policy") if explored else {}),
        }

    def describe(self) -> str:
        runtime = self._runtime_or_none()
        if runtime is None:
            return "kernel shadow: 不可用"
        return runtime.describe()

    def close(self) -> None:
        if self._runtime is not None:
            try:
                self._runtime.close()
            except Exception as exc:  # noqa: BLE001
                log("kernel close failed:", repr(exc))
            finally:
                self._runtime = None
