#!/usr/bin/env python3
"""LAAP 身体图式（Body Schema）：她对自己「这具身体」的可计算自我知识。

依据 /root/workspace/LAAP-BODY-SCHEMA.md（论文 §14「H 不是工具数量，而是可行动
空间、反馈闭环与后果强度」）。身体图式 = 主体对「我这个身体能做什么、会怎么坏、
怎么修」的可计算自我知识，并且这份知识由事件更新、不是写死在 prompt 里的文案。

本模块落四件事：

    声明     capabilities：id/kind/risk(L0-L3)/reversible/authorization/
                          preconditions/effects/cost/latency_ms
    四感     proprioception 本体感：做过什么、成功率、延迟（只由真实动作累积）
             interoception  内感受：身体里缺什么（未接线时 available=False）
             nociception    痛觉：失败/错误/被拒绝/治理拦截
             exteroception  外感受：外部信号（未接线时 available=False）
    恢复     recovery_plan：按失败类型选 checkpoint/rollback/replan/
                          compensate/confirm（反射弧的决策部分）
    接线     wiring：信号 → 产生者 → 消费者 → 延迟（论文 §18 循环顺序）

不伪造原则（对应红线「不伪造记忆/情绪」）：身体图式只记录**真的发生过**的动作与
失败。没有任何动作数据时 reliability 一律是 "insufficient_data"，成功率是 None，
四感里没接线的通道 available=False，绝不写死一个好看的数字。

落盘：root/body.json（原子写 tmp + os.replace），重开实例即恢复。纯标准库。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

STATE_VERSION = 1

# 可靠性判定：动作样本少于这个数时只报 "low_sample"，不报成功率可信度。
MIN_ACTIONS_FOR_RELIABILITY = 5

MAX_FAILURES = 50
MAX_EXTERNAL_SIGNALS = 20
MAX_RECENT_LATENCY = 10
MAX_RECENT_NOCCI = 5

RISK_LEVELS = ("L0", "L1", "L2", "L3")
# 论文 §4.4：budget -= risk × cost。这里把 risk 压成一个系数，cost 取能力声明值。
RISK_WEIGHT = {"L0": 0.01, "L1": 0.02, "L2": 0.05, "L3": 0.15}

AUTH_LEVELS = ("user", "system", "owner")  # 论文口径：user < system < owner
AUTH_RANK = {"user": 1, "system": 2, "owner": 3}

# 失败分类用的关键词。只做「疑似」归类，用于挑恢复路径；真正的恢复仍由
# recovery_plan 的规则决定，分类错也不会擅自执行不可逆动作。
_PERMISSION_HINTS = (
    "permission",
    "denied",
    "not allowed",
    "not permitted",
    "unauthorized",
    "forbidden",
    "eacces",
    "blocked",
    "拒绝",
    "无权限",
    "授权",
)
_TRANSIENT_HINTS = (
    "timeout",
    "timed out",
    "temporar",
    "busy",
    "eagain",
    "rate limit",
    "429",
    "503",
    "try again",
    "超时",
    "瞬时",
    "稍后重试",
)
_STATE_HINTS = (
    "state inconsistent",
    "inconsistent",
    "corrupt",
    "mismatch",
    "stale",
    "unexpected effect",
    "状态可疑",
    "不一致",
    "可疑",
)

# DSH 工具 → Capability（照 LAAP-BODY-SCHEMA.md §5 的表格，风险按红线分级）。
#   L0 只读 / L1 低风险 / L2 有副作用（可撤销）/ L3 不可逆
#   authorization：L0-L1 → user，L2 → system，L3 → owner（对应论文 §4.4 授权）
DEFAULT_CAPABILITIES: List[Dict[str, Any]] = [
    {
        "id": "conversation.reply",
        "kind": "communication",
        "risk": "L0",
        "reversible": True,
        "authorization": "user",
        "cost": 0.15,
        "latency_ms": 800,
        "preconditions": ["session_active"],
        "effects": {"reply_delivered": True},
        "feedback": "conversation.turn",
        "description": "说话（默认能力）：只读世界，不改变世界。",
    },
    {
        "id": "memory.recall",
        "kind": "memory",
        "risk": "L0",
        "reversible": True,
        "authorization": "user",
        "cost": 0.05,
        "latency_ms": 300,
        "preconditions": ["memory_store_exists"],
        "effects": {"facts_returned": True},
        "feedback": "memory.readback",
        "description": "回忆：从长期记忆里取回相关经历/事实。",
    },
    {
        "id": "memory.remember",
        "kind": "memory",
        "risk": "L1",
        "reversible": True,
        "authorization": "user",
        "cost": 0.08,
        "latency_ms": 300,
        "preconditions": ["memory_store_writable"],
        "effects": {"fact_persisted": True},
        "feedback": "memory.writeback",
        "description": "记事：写入长期记忆（可被后续校正覆盖）。",
    },
    {
        "id": "memory.vault",
        "kind": "memory",
        "risk": "L0",
        "reversible": True,
        "authorization": "user",
        "cost": 0.05,
        "latency_ms": 400,
        "preconditions": ["vault_key_available"],
        "effects": {"vault_entry_read": True},
        "feedback": "memory.vault_echo",
        "description": "查加密记忆库：只读，不落明文。",
    },
    {
        "id": "state.inspect",
        "kind": "tool",
        "risk": "L0",
        "reversible": True,
        "authorization": "user",
        "cost": 0.02,
        "latency_ms": 100,
        "preconditions": [],
        "effects": {"state_snapshot_returned": True},
        "feedback": "state.snapshot",
        "description": "看自己的状态（LAAP state 查询）。",
    },
    {
        "id": "world.query",
        "kind": "tool",
        "risk": "L1",
        "reversible": True,
        "authorization": "user",
        "cost": 0.05,
        "latency_ms": 400,
        "preconditions": ["world_model_available"],
        "effects": {"prediction_returned": True},
        "feedback": "world.prediction",
        "description": "世界模型查询：预测下一步世界状态。",
    },
    {
        "id": "schedule.manage",
        "kind": "tool",
        "risk": "L2",
        "reversible": True,
        "authorization": "system",
        "cost": 0.10,
        "latency_ms": 600,
        "preconditions": ["schedule_backend_available"],
        "effects": {"schedule_changed": True},
        "feedback": "schedule.echo",
        "description": "建/改日程：有副作用，但可撤销。",
    },
    {
        "id": "file.read",
        "kind": "tool",
        "risk": "L1",
        "reversible": True,
        "authorization": "user",
        "cost": 0.03,
        "latency_ms": 100,
        "preconditions": ["path_readable"],
        "effects": {"text_returned": True},
        "feedback": "tool.result",
        "description": "读文件：只读。",
    },
    {
        "id": "file.write",
        "kind": "tool",
        "risk": "L2",
        "reversible": True,
        "authorization": "system",
        "cost": 0.10,
        "latency_ms": 200,
        "preconditions": ["path_writable", "backup_available"],
        "effects": {"file_replaced": True},
        "feedback": "tool.result",
        "description": "写文件：有副作用；有备份才可逆。",
    },
    {
        "id": "shell.exec",
        "kind": "body-control",
        "risk": "L3",
        "reversible": False,
        "authorization": "owner",
        "cost": 0.30,
        "latency_ms": 2000,
        "preconditions": ["command_allowed", "user_confirmed"],
        "effects": {"process_effect_applied": True},
        "feedback": "tool.result",
        "description": "执行命令：高风险、不可逆，必须 owner 确认。",
    },
    {
        "id": "notify.send",
        "kind": "communication",
        "risk": "L1",
        "reversible": True,
        "authorization": "user",
        "cost": 0.05,
        "latency_ms": 300,
        "preconditions": ["notification_backend_available"],
        "effects": {"notification_delivered": True},
        "feedback": "notify.echo",
        "description": "给用户发通知：低风险、可忽略。",
    },
]


# ── 小工具 ─────────────────────────────────────────────────────────────
def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _round3(value: float) -> float:
    return round(float(value), 3)


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _iso_from_epoch(ts: float) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(float(ts)))


def _now_iso() -> str:
    return _iso_from_epoch(time.time())


def _classify_error(error_text: str) -> str:
    """把错误文本归成 permission / transient / state / unknown 四类。

    只做关键词归类，用于挑恢复路径；分类不确定时走「检查点」而不是盲重试。
    """
    text = str(error_text or "").strip().lower()
    if not text:
        return "unknown"
    if any(hint in text for hint in _PERMISSION_HINTS):
        return "permission"
    if any(hint in text for hint in _STATE_HINTS):
        return "state"
    if any(hint in text for hint in _TRANSIENT_HINTS):
        return "transient"
    return "unknown"


def _blank_action() -> Dict[str, Any]:
    return {
        "count": 0,
        "successes": 0,
        "failures": 0,
        "latency_sum": 0.0,
        "latency_samples": 0,
        "recent_latency": [],
        "last_ts": "",
        "last_success": None,
        "last_error": "",
        "last_effects": None,
    }


def _mean_latency(entry: Dict[str, Any]) -> Optional[float]:
    samples = _as_int(entry.get("latency_samples"), 0)
    if samples <= 0:
        return None
    return round(_as_float(entry.get("latency_sum"), 0.0) / samples, 1)


class BodySchema:
    """身体图式：capability 声明 + 四感 + 恢复策略 + 神经接线表。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "body.json"
        self._lock = threading.RLock()
        self._capabilities: Dict[str, Dict[str, Any]] = {}
        self._actions: Dict[str, Dict[str, Any]] = {}
        self._failures: List[Dict[str, Any]] = []
        self._streaks: Dict[str, int] = {}
        self._energy: Dict[str, Any] = {"safety_budget": 1.0, "steps_used": 0}
        self._interoception: Dict[str, Any] = {
            "available": False,
            "needs": {},
            "setpoints": {},
            "source": "",
            "updated_at": "",
        }
        self._exteroception: Dict[str, Any] = {
            "available": False,
            "signals": [],
            "updated_at": "",
        }
        self._updated_at = ""
        self._load()

    # ── 落盘基础 ─────────────────────────────────────────────────────
    def _read_json(self, path: Path) -> Any:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None

    def _write_json_atomic(self, path: Path, payload: Any) -> None:
        tmp = path.with_name("%s.%s.tmp" % (path.name, os.getpid()))
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
        finally:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass

    def _save(self) -> None:
        self._updated_at = _now_iso()
        payload = {
            "version": STATE_VERSION,
            "capabilities": self._capabilities,
            "actions": self._actions,
            "failures": self._failures[-MAX_FAILURES:],
            "streaks": self._streaks,
            "energy": self._energy,
            "interoception": self._interoception,
            "exteroception": self._exteroception,
            "updated_at": self._updated_at,
        }
        self._write_json_atomic(self.path, payload)

    # ── 读回（重开恢复）─────────────────────────────────────────────
    def _load(self) -> None:
        data = self._read_json(self.path)
        if not isinstance(data, dict) or _as_int(data.get("version"), 0) != STATE_VERSION:
            return

        raw_caps = data.get("capabilities") or {}
        if isinstance(raw_caps, dict):
            for cap_id, cap in raw_caps.items():
                if isinstance(cap, dict) and str(cap.get("id") or cap_id):
                    record = dict(cap)
                    record["id"] = str(cap.get("id") or cap_id)
                    self._capabilities[record["id"]] = record

        raw_actions = data.get("actions") or {}
        if isinstance(raw_actions, dict):
            for cap_id, entry in raw_actions.items():
                if not isinstance(entry, dict):
                    continue
                action = _blank_action()
                action["count"] = _as_int(entry.get("count"), 0)
                action["successes"] = _as_int(entry.get("successes"), 0)
                action["failures"] = _as_int(entry.get("failures"), 0)
                action["latency_sum"] = _as_float(entry.get("latency_sum"), 0.0)
                action["latency_samples"] = _as_int(entry.get("latency_samples"), 0)
                recent = entry.get("recent_latency") or []
                action["recent_latency"] = [
                    _as_float(item, 0.0) for item in recent if isinstance(item, (int, float))
                ][-MAX_RECENT_LATENCY:]
                action["last_ts"] = str(entry.get("last_ts") or "")
                last_success = entry.get("last_success")
                action["last_success"] = None if last_success is None else bool(last_success)
                action["last_error"] = str(entry.get("last_error") or "")
                action["last_effects"] = entry.get("last_effects")
                self._actions[str(cap_id)] = action

        raw_failures = data.get("failures") or []
        if isinstance(raw_failures, list):
            self._failures = [item for item in raw_failures if isinstance(item, dict)][
                -MAX_FAILURES:
            ]

        raw_streaks = data.get("streaks") or {}
        if isinstance(raw_streaks, dict):
            self._streaks = {
                str(key): max(0, _as_int(value, 0)) for key, value in raw_streaks.items()
            }

        raw_energy = data.get("energy") or {}
        if isinstance(raw_energy, dict):
            self._energy = {
                "safety_budget": _round3(
                    _clamp01(_as_float(raw_energy.get("safety_budget"), 1.0))
                ),
                "steps_used": max(0, _as_int(raw_energy.get("steps_used"), 0)),
            }

        raw_intero = data.get("interoception") or {}
        if isinstance(raw_intero, dict) and raw_intero.get("available"):
            needs = raw_intero.get("needs") or {}
            self._interoception = {
                "available": bool(needs),
                "needs": {
                    str(key): _as_float(value, 0.0) for key, value in needs.items()
                },
                "setpoints": {
                    str(key): _as_float(value, 0.0)
                    for key, value in (raw_intero.get("setpoints") or {}).items()
                },
                "source": str(raw_intero.get("source") or ""),
                "updated_at": str(raw_intero.get("updated_at") or ""),
            }

        raw_extero = data.get("exteroception") or {}
        if isinstance(raw_extero, dict):
            signals = raw_extero.get("signals") or []
            if isinstance(signals, list):
                self._exteroception = {
                    "available": bool(signals),
                    "signals": [item for item in signals if isinstance(item, dict)][
                        -MAX_EXTERNAL_SIGNALS:
                    ],
                    "updated_at": str(raw_extero.get("updated_at") or ""),
                }

        self._updated_at = str(data.get("updated_at") or "")

    # ── 声明层：登记能力 ────────────────────────────────────────────
    def register(self, capability: dict) -> dict:
        """校验并登记一个 Capability，返回归一化后的声明。

        必填：id / kind / risk(L0-L3) / reversible(bool) / authorization(user|system|owner)。
        校验失败抛 ValueError（身体图式不接受无法核对的声明）。
        """
        if not isinstance(capability, dict):
            raise ValueError("capability 必须是 dict")
        for field in ("id", "kind", "risk", "reversible", "authorization"):
            if field not in capability:
                raise ValueError("capability 缺少必填字段: %s" % field)

        cap_id = str(capability.get("id") or "").strip()
        if not cap_id:
            raise ValueError("capability.id 不能为空")
        kind = str(capability.get("kind") or "").strip()
        if not kind:
            raise ValueError("capability.kind 不能为空")
        risk = str(capability.get("risk") or "").strip().upper()
        if risk not in RISK_LEVELS:
            raise ValueError("capability.risk 必须是 L0/L1/L2/L3，收到: %r" % capability.get("risk"))
        reversible = capability.get("reversible")
        if not isinstance(reversible, bool):
            raise ValueError("capability.reversible 必须是 bool")
        authorization = str(capability.get("authorization") or "").strip().lower()
        if authorization not in AUTH_LEVELS:
            raise ValueError(
                "capability.authorization 必须是 user/system/owner，收到: %r"
                % capability.get("authorization")
            )

        preconditions = capability.get("preconditions") or []
        if isinstance(preconditions, str):
            preconditions = [preconditions]
        if not isinstance(preconditions, list):
            raise ValueError("capability.preconditions 必须是 list")
        effects = capability.get("effects") or {}
        if not isinstance(effects, dict):
            raise ValueError("capability.effects 必须是 dict")

        cost = _clamp01(_as_float(capability.get("cost"), 0.0))
        latency_ms = max(0, _as_int(capability.get("latency_ms"), 0))
        feedback = str(capability.get("feedback") or "").strip()
        if not feedback:
            feedback = {
                "memory": "memory.readback",
                "communication": "conversation.turn",
            }.get(kind, "tool.result")

        record: Dict[str, Any] = {
            "id": cap_id,
            "kind": kind,
            "risk": risk,
            "reversible": reversible,
            "authorization": authorization,
            "preconditions": [str(item) for item in preconditions],
            "effects": dict(effects),
            "cost": _round3(cost),
            "latency_ms": latency_ms,
            "feedback": feedback,
            "description": str(capability.get("description") or ""),
            "registered_at": str(capability.get("registered_at") or _now_iso()),
        }
        with self._lock:
            self._capabilities[cap_id] = record
            self._ensure_action(cap_id)
            self._save()
            return dict(record)

    def register_default_dsh(self) -> list:
        """把 DSH 工具登记成身体（11 个能力的静态表，重复调用是幂等的）。

        返回登记后的声明列表（每项是 dict，含 id/kind/risk/...）。
        """
        registered: List[Dict[str, Any]] = []
        with self._lock:
            for spec in DEFAULT_CAPABILITIES:
                registered.append(self.register(dict(spec)))
        return registered

    def capability_ids(self) -> List[str]:
        with self._lock:
            return sorted(self._capabilities)

    def get_capability(self, capability_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            cap = self._capabilities.get(str(capability_id or ""))
            return dict(cap) if cap else None

    # sidecar 接线用：DSH 工具名 → 已登记的 capability id。映射不到返回 ""，
    # 不硬凑（不伪造「我知道这个工具属于哪块身体」）。
    _TOOL_ALIASES = {
        "read": "file.read",
        "file_read": "file.read",
        "write": "file.write",
        "edit": "file.write",
        "file_write": "file.write",
        "bash": "shell.exec",
        "shell": "shell.exec",
        "sh": "shell.exec",
        "exec": "shell.exec",
        "schedule": "schedule.manage",
        "schedule_create": "schedule.manage",
        "notify": "notify.send",
        "recall": "memory.recall",
        "laap_recall": "memory.recall",
        "remember": "memory.remember",
        "laap_remember": "memory.remember",
        "vault": "memory.vault",
        "laap_vault": "memory.vault",
        "state": "state.inspect",
        "laap_state": "state.inspect",
        "world": "world.query",
        "world_query": "world.query",
        "reply": "conversation.reply",
        "chat": "conversation.reply",
        # 接线时补的 DSH 工具名（Lead 复核）
        "schedule_list": "schedule.manage",
        "schedule_edit": "schedule.manage",
        "schedule_view": "schedule.manage",
        "laap_reflect": "conversation.reply",
        "laap_intent": "state.inspect",
        "laap_meta": "state.inspect",
        "laap_bond": "state.inspect",
        "laap_decide": "state.inspect",
        "laap_expr": "conversation.reply",
        "grep": "file.read",
        "glob": "file.read",
    }

    def capability_for_tool(self, tool_name: str) -> str:
        """把 DSH 工具名映射成已登记的 capability id（接线用）；认不出就返回 ""。"""
        key = str(tool_name or "").strip().lower()
        if not key:
            return ""
        cap_id = self._TOOL_ALIASES.get(key, "")
        if not cap_id:
            return ""
        with self._lock:
            return cap_id if cap_id in self._capabilities else ""

    # ── 动作层：本体感 + 痛觉 ───────────────────────────────────────
    def _ensure_action(self, cap_id: str) -> Dict[str, Any]:
        entry = self._actions.get(cap_id)
        if entry is None:
            entry = _blank_action()
            self._actions[cap_id] = entry
        return entry

    @staticmethod
    def _streak_key(cap_id: str, error_class: str) -> str:
        return "%s::%s" % (cap_id, error_class or "unknown")

    def _streak_for(self, cap_id: str, error_class: str) -> int:
        return int(self._streaks.get(self._streak_key(cap_id, error_class)) or 0)

    def _reset_streak(self, cap_id: str) -> None:
        prefix = cap_id + "::"
        for key in [key for key in self._streaks if key.startswith(prefix)]:
            del self._streaks[key]

    def record_action(
        self,
        capability_id: str,
        *,
        success: bool,
        latency_ms: int = 0,
        error: str = "",
        effects: Optional[dict] = None,
    ) -> dict:
        """记录一次真实动作：更新本体感（次数/成功率/延迟）与痛觉（失败）。

        只记录真的发生过的动作；capability 没登记也照样记录（动作是事实，
        能力声明是知识，两者不能互相伪造），返回值里 registered=False 提示。
        """
        cap_id = str(capability_id or "").strip()
        if not cap_id:
            raise ValueError("record_action 需要 capability_id")
        success = bool(success)
        latency = max(0, _as_int(latency_ms, 0))
        error_text = str(error or "").strip()[:200]
        error_class = "" if success else _classify_error(error_text)
        ts = _now_iso()

        with self._lock:
            registered = cap_id in self._capabilities
            cap = self._capabilities.get(cap_id) or {}
            entry = self._ensure_action(cap_id)
            entry["count"] = _as_int(entry.get("count"), 0) + 1
            entry["last_ts"] = ts
            entry["last_success"] = success
            if success:
                entry["successes"] = _as_int(entry.get("successes"), 0) + 1
                entry["last_error"] = ""
                self._reset_streak(cap_id)
                failure_record = None
            else:
                entry["failures"] = _as_int(entry.get("failures"), 0) + 1
                entry["last_error"] = error_text
                key = self._streak_key(cap_id, error_class)
                self._streaks[key] = int(self._streaks.get(key) or 0) + 1
                failure_record = {
                    "ts": ts,
                    "capability_id": cap_id,
                    "error": error_text,
                    "error_class": error_class,
                    "latency_ms": latency,
                }
                self._failures.append(failure_record)
                if len(self._failures) > MAX_FAILURES:
                    self._failures = self._failures[-MAX_FAILURES:]

            if latency > 0:
                entry["latency_sum"] = _as_float(entry.get("latency_sum"), 0.0) + latency
                entry["latency_samples"] = _as_int(entry.get("latency_samples"), 0) + 1
                recent = list(entry.get("recent_latency") or [])
                recent.append(float(latency))
                entry["recent_latency"] = recent[-MAX_RECENT_LATENCY:]
            if isinstance(effects, dict):
                entry["last_effects"] = {"effects": dict(effects), "ts": ts}

            # 能量：论文 §4.4 的 budget -= risk × cost（本地记账；内核侧可用
            # sync_energy() 覆盖，同步值优先）。
            risk = str(cap.get("risk") or "L1")
            cost = _clamp01(_as_float(cap.get("cost"), 0.05))
            spend = RISK_WEIGHT.get(risk, 0.02) * (0.5 + cost)
            budget = _as_float(self._energy.get("safety_budget"), 1.0) - spend
            self._energy["safety_budget"] = round(_clamp01(budget), 4)
            self._energy["steps_used"] = _as_int(self._energy.get("steps_used"), 0) + 1

            self._save()

            total = sum(_as_int(item.get("count"), 0) for item in self._actions.values())
            successes = sum(
                _as_int(item.get("successes"), 0) for item in self._actions.values()
            )
            streak = self._streak_for(cap_id, error_class)
            return {
                "ok": True,
                "capability_id": cap_id,
                "registered": registered,
                "success": success,
                "error_class": error_class,
                "actions": total,
                "capability_actions": _as_int(entry.get("count"), 0),
                "success_rate": _round3(successes / total) if total else None,
                "latency_ms": {
                    "last": latency if latency > 0 else None,
                    "mean": _mean_latency(entry),
                },
                "failure": failure_record,
                "streak": streak,
                "energy": dict(self._energy),
                "warning": ""
                if registered
                else "未登记能力：动作仍被如实记录，但不伪造能力声明",
            }

    # ── 四感 ────────────────────────────────────────────────────────
    @staticmethod
    def _reliability(total_actions: int, successes: int) -> str:
        """可靠性判定：没有数据就是 insufficient_data，绝不编造成功率。"""
        if total_actions <= 0:
            return "insufficient_data"
        if total_actions < MIN_ACTIONS_FOR_RELIABILITY:
            return "low_sample"
        rate = successes / float(total_actions)
        if rate >= 0.9:
            return "high"
        if rate >= 0.7:
            return "moderate"
        return "low"

    def body_state(self) -> dict:
        """四感 + actuators + permissions + energy（每轮进状态，可以少说不能不知道）。"""
        with self._lock:
            total = 0
            successes = 0
            failures = 0
            latency_sum = 0.0
            latency_samples = 0
            recent_latency: List[float] = []
            last_action: Optional[Dict[str, Any]] = None
            per_capability: Dict[str, Dict[str, Any]] = {}

            for cap_id, entry in self._actions.items():
                count = _as_int(entry.get("count"), 0)
                succ = _as_int(entry.get("successes"), 0)
                fail = _as_int(entry.get("failures"), 0)
                total += count
                successes += succ
                failures += fail
                latency_sum += _as_float(entry.get("latency_sum"), 0.0)
                latency_samples += _as_int(entry.get("latency_samples"), 0)
                for item in entry.get("recent_latency") or []:
                    recent_latency.append(_as_float(item, 0.0))
                if count <= 0:
                    continue
                ts = str(entry.get("last_ts") or "")
                per_capability[cap_id] = {
                    "actions": count,
                    "successes": succ,
                    "failures": fail,
                    "success_rate": _round3(succ / count),
                    "mean_latency_ms": _mean_latency(entry),
                    "last_ts": ts,
                    "last_error": str(entry.get("last_error") or ""),
                    "last_effects": entry.get("last_effects"),
                }
                if ts and (last_action is None or ts >= str(last_action.get("at") or "")):
                    last_action = {
                        "capability_id": cap_id,
                        "success": bool(entry.get("last_success")),
                        "error": str(entry.get("last_error") or ""),
                        "at": ts,
                    }

            proprioception = {
                "available": total > 0,
                "actions": total,
                "successes": successes,
                "failures": failures,
                "success_rate": None if total <= 0 else _round3(successes / total),
                "reliability": self._reliability(total, successes),
                "last_action": last_action,
                "latency_ms": {
                    "samples": latency_samples,
                    "mean": None
                    if latency_samples <= 0
                    else round(latency_sum / latency_samples, 1),
                    "recent": recent_latency[-MAX_RECENT_LATENCY:],
                },
                "per_capability": per_capability,
                "note": ""
                if total > 0
                else "还没有可验证的身体记录（没有任何真实动作事件）。",
            }

            interoception = {
                "available": bool(self._interoception.get("available")),
                "needs": dict(self._interoception.get("needs") or {}),
                "setpoints": dict(self._interoception.get("setpoints") or {}),
                "source": str(self._interoception.get("source") or ""),
                "updated_at": str(self._interoception.get("updated_at") or ""),
                "note": ""
                if self._interoception.get("available")
                else "未接线：还没有收到内核/PSI 的需求强度，内感受不可用（不编造）。",
            }

            nociception_recent = [dict(item) for item in self._failures[-MAX_RECENT_NOCCI:]]
            nociception = {
                "available": bool(self._failures),
                "count": len(self._failures),
                "recent": nociception_recent,
                "last_error": str(
                    (self._failures[-1].get("error") if self._failures else "") or ""
                ),
                "note": ""
                if self._failures
                else "还没有记录过失败（这不代表不会坏）。",
            }

            exteroception = {
                "available": bool(self._exteroception.get("available")),
                "count": len(self._exteroception.get("signals") or []),
                "signals": [dict(item) for item in (self._exteroception.get("signals") or [])][
                    -MAX_EXTERNAL_SIGNALS:
                ],
                "updated_at": str(self._exteroception.get("updated_at") or ""),
                "note": ""
                if self._exteroception.get("available")
                else "未接线：外部信号还没有汇入身体，外感受不可用（不编造）。",
            }

            actuators = [
                {
                    "id": cap_id,
                    "kind": str(cap.get("kind") or ""),
                    "risk": str(cap.get("risk") or ""),
                    "reversible": bool(cap.get("reversible")),
                    "authorization": str(cap.get("authorization") or ""),
                    "cost": _round3(_as_float(cap.get("cost"), 0.0)),
                    "latency_ms": _as_int(cap.get("latency_ms"), 0),
                    "feedback": str(cap.get("feedback") or ""),
                }
                for cap_id, cap in sorted(self._capabilities.items())
            ]
            permissions = {
                cap_id: str(cap.get("authorization") or "")
                for cap_id, cap in sorted(self._capabilities.items())
            }
            budget = _round3(_as_float(self._energy.get("safety_budget"), 1.0))
            energy = {
                "safety_budget": budget,
                "steps_used": _as_int(self._energy.get("steps_used"), 0),
                "prudent_mode": budget <= 0.2,  # 论文 §17：预算见底进审慎模式
            }

            return {
                "version": STATE_VERSION,
                "proprioception": proprioception,
                "interoception": interoception,
                "nociception": nociception,
                "exteroception": exteroception,
                "actuators": actuators,
                "permissions": permissions,
                "energy": energy,
                "updated_at": self._updated_at,
            }

    # ── 恢复策略（反射弧的决策部分）──────────────────────────────────
    def recovery_plan(self, failure: dict) -> dict:
        """按失败类型选恢复路径：checkpoint / rollback / replan / compensate / confirm。

        规则（LAAP-BODY-SCHEMA.md §5 / §4.3）：
          - 授权被拒      → confirm（strategy=escalate）：拒绝不是重试的理由；
          - 不可逆 / L3   → confirm（strategy=irreversible_confirm）：不能赌；
          - 连续同类失败>=3 → replan：继续重试没有信息增量；
          - 状态可疑      → checkpoint：先固化已知事实再继续；
          - 瞬时 / 超时   → compensate（strategy=retry）：带退避重试；
          - 效果可疑且可逆 → rollback：回到动作前状态；
          - 其余未识别    → checkpoint（strategy=inspect）：不盲重试。
        """
        if not isinstance(failure, dict):
            failure = {"error": str(failure)}

        with self._lock:
            cap_id = str(
                failure.get("capability_id")
                or failure.get("capability")
                or failure.get("id")
                or ""
            ).strip()
            error = str(failure.get("error") or failure.get("message") or "").strip()
            inferred = _classify_error(error)
            declared = str(
                failure.get("error_class")
                or failure.get("kind")
                or failure.get("type")
                or ""
            ).strip().lower()
            error_class = declared or inferred

            cap = self._capabilities.get(cap_id) or {}
            risk = str(failure.get("risk") or cap.get("risk") or "").strip().upper()
            reversible = failure.get("reversible")
            if not isinstance(reversible, bool):
                reversible = bool(cap.get("reversible", True))

            streak = max(
                self._streak_for(cap_id, error_class),
                self._streak_for(cap_id, inferred),
            )
            explicit = failure.get("consecutive")
            if explicit is not None:
                streak = max(streak, max(0, _as_int(explicit, 0)))

            irreversible = (
                risk == "L3"
                or reversible is False
                or error_class in ("irreversible", "destructive")
            )

            if error_class == "permission":
                action, strategy = "confirm", "escalate"
                why = (
                    "授权被拒（%s）：换参数重试只会绕过边界，正确路径是升级到 "
                    "用户/owner 确认。" % (error or "permission")
                )
            elif irreversible:
                action, strategy = "confirm", "irreversible_confirm"
                why = (
                    "能力 %s 是不可逆/L3 动作（risk=%s, reversible=%s）：失败后不能靠"
                    "重试或回滚解决，必须 owner 确认。" % (cap_id or "?", risk or "?", reversible)
                )
            elif streak >= 3:
                action, strategy = "replan", "replan"
                why = (
                    "同类失败已连续 %d 次：继续重试没有信息增量，应重规划目标或换一条"
                    "能力完成同一意图。" % streak
                )
            elif error_class == "state":
                action, strategy = "checkpoint", "checkpoint"
                why = (
                    "状态可疑（%s）：先落检查点，把已知事实固化，避免在可能被污染的状态上"
                    "叠加动作。" % (error or "state")
                )
            elif error_class == "transient":
                action, strategy = "compensate", "retry"
                why = (
                    "瞬时错误/超时（%s）：最轻的失败，先带退避补偿重试，不必升级。"
                    % (error or "transient")
                )
            elif bool(failure.get("effects_uncertain")) and reversible:
                action, strategy = "rollback", "rollback"
                why = "动作可能已改变世界但效果不可核对，且该能力可逆：回滚到动作前状态。"
            else:
                action, strategy = "checkpoint", "inspect"
                why = (
                    "未识别的失败（error_class=%s）：先检查点 + 核对状态，不盲重试。"
                    % error_class
                )

            return {
                "action": action,
                "strategy": strategy,
                "why": why,
                "capability_id": cap_id,
                "error": error[:200],
                "error_class": error_class,
                "risk": risk or "unknown",
                "reversible": reversible,
                "consecutive_same_failure": streak,
                "budget_left": _round3(_as_float(self._energy.get("safety_budget"), 1.0)),
            }

    # ── 神经接线表（信号 → 产生者 → 消费者 → 延迟）────────────────────
    def wiring(self) -> list:
        """通路表：每条至少 8 条，signal/producer/consumer/latency 齐全。

        顺序依据论文 §18 的内核循环：事件→感知→竞争→注意→预测→需求/目标→
        规划→授权→行动→观察→误差→记忆/自我→元认知→检查点。
        """
        return [
            {
                "signal": "user.message",
                "producer": "DSH 会话",
                "consumer": "内核 perceive + 身体外感受",
                "latency": "即时",
                "arc": "reflex",
                "capability": "conversation.reply",
                "note": "主要外感受；进工作空间竞争",
            },
            {
                "signal": "schedule.tick",
                "producer": "日程",
                "consumer": "内核 step（主动性）",
                "latency": "分钟级",
                "arc": "modulatory",
                "capability": "schedule.manage",
                "note": "「无 prompt 也要活」的驱动源",
            },
            {
                "signal": "tool.result",
                "producer": "身体 actuators",
                "consumer": "本体感 + 预测误差",
                "latency": "秒级",
                "arc": "predictive",
                "capability": "file.read",
                "note": "行动回显：record_action(success=True)",
            },
            {
                "signal": "tool.error",
                "producer": "身体 actuators",
                "consumer": "痛觉 + 恢复决策",
                "latency": "秒级",
                "arc": "reflex",
                "capability": "shell.exec",
                "note": "失败恢复入口：record_action(success=False) → recovery_plan",
            },
            {
                "signal": "need.sync",
                "producer": "PSI 需求",
                "consumer": "内核 vector（P2 已接）",
                "latency": "每轮",
                "arc": "modulatory",
                "note": "内感受的数据源；未同步时 interoception.available=False",
            },
            {
                "signal": "workspace.candidate",
                "producer": "各器官（记忆/世界/自我）",
                "consumer": "工作空间竞争",
                "latency": "每轮",
                "arc": "predictive",
                "note": "竞争中胜者进注意",
            },
            {
                "signal": "prediction.error",
                "producer": "预测器",
                "consumer": "记忆巩固 / 自我模型 / 元认知",
                "latency": "每轮",
                "arc": "predictive",
                "note": "学习弧的起点；没有误差反思会退化成自我解释",
            },
            {
                "signal": "governance.block",
                "producer": "安全内核",
                "consumer": "痛觉 + 元认知 + 目标重排",
                "latency": "即时",
                "arc": "reflex",
                "capability": "file.write",
                "note": "L0/L1 拦截；进 nociception，恢复路径选 confirm/escalate",
            },
            {
                "signal": "reflect",
                "producer": "会话收尾",
                "consumer": "校准 + 自传 + 养成巩固",
                "latency": "每轮",
                "arc": "modulatory",
                "capability": "state.inspect",
                "note": "已接：drive/self_view/kernel",
            },
            {
                "signal": "energy.tick",
                "producer": "身体能量",
                "consumer": "内核 planner（预算约束）",
                "latency": "每步",
                "arc": "modulatory",
                "note": "budget -= risk×cost；见底进 prudent_mode",
            },
            {
                "signal": "body.state",
                "producer": "身体图式",
                "consumer": "state() / prompt / summary",
                "latency": "每轮",
                "arc": "modulatory",
                "capability": "state.inspect",
                "note": "四感 + actuators + permissions + energy",
            },
            {
                "signal": "memory.consolidate",
                "producer": "养成存储（P3）",
                "consumer": "语义事实 / 人格快照",
                "latency": "每轮收尾",
                "arc": "modulatory",
                "capability": "memory.remember",
                "note": "已接：P3 cultivate",
            },
        ]

    # ── 能量 / 四感的外部同步（接线由 Lead 做）────────────────────────
    def sync_energy(
        self, *, safety_budget: Optional[float] = None, steps_used: Optional[int] = None
    ) -> dict:
        """从内核/P2 同步安全预算与步数（同步值覆盖本地记账）。"""
        with self._lock:
            if safety_budget is not None:
                self._energy["safety_budget"] = _round3(
                    _clamp01(_as_float(safety_budget, 1.0))
                )
            if steps_used is not None:
                self._energy["steps_used"] = max(0, _as_int(steps_used, 0))
            self._save()
            return dict(self._energy)

    def sync_interoception(
        self,
        needs: Optional[dict] = None,
        *,
        setpoints: Optional[dict] = None,
        source: str = "psi",
    ) -> dict:
        """内感受接线：喂入内核 need 强度。没数据就保持 available=False。"""
        if not isinstance(needs, dict) or not needs:
            return {"available": False, "reason": "no_needs_provided"}
        clean = {
            str(key): _round3(_as_float(value, 0.0))
            for key, value in needs.items()
            if isinstance(value, (int, float))
        }
        if not clean:
            return {"available": False, "reason": "no_numeric_needs"}
        with self._lock:
            self._interoception = {
                "available": True,
                "needs": clean,
                "setpoints": {
                    str(key): _round3(_as_float(value, 0.0))
                    for key, value in (setpoints or {}).items()
                    if isinstance(value, (int, float))
                },
                "source": str(source or ""),
                "updated_at": _now_iso(),
            }
            self._save()
            return dict(self._interoception)

    def record_external(self, signal: str, detail: str = "") -> dict:
        """外感受接线：记录一条真实外部信号（user.message / schedule.tick 等）。"""
        name = str(signal or "").strip()
        if not name:
            raise ValueError("record_external 需要 signal 名")
        with self._lock:
            signals = list(self._exteroception.get("signals") or [])
            signals.append(
                {
                    "signal": name,
                    "detail": str(detail or "")[:200],
                    "ts": _now_iso(),
                }
            )
            self._exteroception = {
                "available": True,
                "signals": signals[-MAX_EXTERNAL_SIGNALS:],
                "updated_at": _now_iso(),
            }
            self._save()
            return {
                "available": True,
                "count": len(self._exteroception["signals"]),
                "signals": [dict(item) for item in self._exteroception["signals"]],
            }

    # ── 摘要（供 state()/prompt 用）─────────────────────────────────
    def summary(self) -> dict:
        state = self.body_state()
        proprioception = state["proprioception"]
        nociception = state["nociception"]
        interoception = state["interoception"]
        exteroception = state["exteroception"]
        result: Dict[str, Any] = {
            "capabilities": len(self._capabilities),
            "actuators": len(state["actuators"]),
            "neuro": {
                "proprioception": proprioception["actions"],
                "interoception": len(interoception.get("needs") or {}),
                "nociception": nociception["count"],
                "exteroception": exteroception["count"],
            },
            "available": {
                "proprioception": proprioception["available"],
                "interoception": interoception["available"],
                "nociception": nociception["available"],
                "exteroception": exteroception["available"],
            },
            "reliability": proprioception["reliability"],
            "success_rate": proprioception["success_rate"],
            "failures": nociception["count"],
            "wiring_count": len(self.wiring()),
            "energy": dict(state["energy"]),
            "permissions": dict(state["permissions"]),
            "updated_at": state.get("updated_at") or self._updated_at,
        }
        if proprioception["actions"] <= 0:
            result["note"] = "还没有可验证的身体记录：没有真实动作事件，不报告成功率。"
        return result
