#!/usr/bin/env python3
"""LAAP sidecar — JSONL bridge over the laap-AGI cognitive engines.

Runs as a long-lived child process of the DSH ``laap-lifeform`` Host plugin.
Reads one JSON request per line on stdin, writes one JSON response per line on
stdout. Everything else goes to stderr.

Engines used (from the laap-AGI checkout, pinned by LAAP_ROOT):
  - laap.agi.conscious.ConsciousStream   global workspace, qualia, attention, narrative
  - laap.agi.memory_system               episodic / semantic / procedural memory
  - laap.agi.self_model.EmergentSelfModel  learned skills, calibration, autobiography

The five-need PSI loop lives in laap_core.SetpointPsiEngine (setpoint
deprivation), not in the legacy psi_core engine.

The sidecar owns no model calls: the DSH model is the voice cortex. State is
persisted atomically under --state-dir so a restart resumes the same life.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import sys
import time
import traceback
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from laap_core import SETPOINT, CoreDynamics, SetpointPsiEngine
from laap_identity import format_anchor, load_identity
from laap_drive import DriveEngine
from laap_purpose import PurposeEngine
from laap_expr import Bond, ExpressionStyle
from laap_memory_ext import MemoryExt, SemanticIndex, WorkingMemory
from laap_meta import MetaView
from laap_self import SelfView
from laap_world import WorldView
from laap_workspace import SalienceWorkspace
from laap_eval import GroundTruth, resolve_outcome
from laap_predict import PredictionLedger
from laap_bus import CognitiveBus
from laap_kernels import KernelRegistry
from laap_contract import TransitionLog, digest as contract_digest, project as project_contract
from laap_provenance import ProvenanceStore
from laap_memory_quality import (LexicalMemoryIndex, cleanup_engines, contains_junk_marker,
                                 merge_recall)
from laap_memory_field import MemoryField, need_tags_from_text
from laap_stream import ConsciousStreamJournal
from laap_relationship import (RelationshipKernel, days_since, relationship_since,
                               repair_bond_clock)
from laap_identity_kernel import IdentityKernel
from laap_voice import VoiceStore, check_style
from laap_body_v2 import BodySchemaV2
from laap_nervous_system import NervousSystem
from laap_dynamics import DynamicsEngine, metacognitive_gate
from laap_redact import redact_sensitive
from laap_narrative import NarrativeEngine
from laap_beliefs import BeliefStore, extract_owner_facts
from laap_agency import AgencyEngine, independent_success
from laap_persona import PersonaEngine
from laap_diary import DiaryEngine
from laap_memory_eval import rerank_results

LOG_PREFIX = "[laap-sidecar]"


def log(*parts: Any) -> None:
    print(LOG_PREFIX, *parts, file=sys.stderr, flush=True)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def parse_due(value: Any) -> float:
    """Accept an epoch-second number or an ISO timestamp; return 0.0 when absent."""
    if value is None or value == "":
        return 0.0
    if type(value) in (int, float):
        return max(0.0, float(value))
    text = str(value).strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        from datetime import datetime

        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.astimezone()
        return max(0.0, parsed.timestamp())
    except Exception:  # noqa: BLE001
        return 0.0


# ────────────────────────────────────────────────────────────────────────────
# Engine imports (deferred so --help and early errors stay readable)
# ────────────────────────────────────────────────────────────────────────────

def load_engines(laap_root: Path):
    if str(laap_root) not in sys.path:
        sys.path.insert(0, str(laap_root))

    from laap.agi.conscious import ConsciousStream  # noqa: E402
    from laap.agi.memory_system import (  # noqa: E402
        EpisodicMemory,
        MemoryPriority,
        MemoryTrace,
        MemoryType,
        ProceduralMemory,
        SemanticMemory,
    )
    from laap.agi.self_model import (  # noqa: E402
        AutobiographicalEvent,
        EmergentSelfModel,
        SkillProfile,
    )

    return {
        "ConsciousStream": ConsciousStream,
        "EpisodicMemory": EpisodicMemory,
        "SemanticMemory": SemanticMemory,
        "ProceduralMemory": ProceduralMemory,
        "MemoryPriority": MemoryPriority,
        "MemoryTrace": MemoryTrace,
        "MemoryType": MemoryType,
        "EmergentSelfModel": EmergentSelfModel,
        "AutobiographicalEvent": AutobiographicalEvent,
        "SkillProfile": SkillProfile,
    }


# ────────────────────────────────────────────────────────────────────────────
# Lifeform
# ────────────────────────────────────────────────────────────────────────────

DEFAULT_PERSONA = {
    "name": "LAAP",
    "archetype": "deepseek",
    "origin": "laap-AGI",
    "born_at": "",
    "anchor": "我是 LAAP，我记得我是谁",
    "self_model": "我思考，所以我在这里",
}

MOOD_WORDS = {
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


class LaapLifeform:
    """Small, dependency-free wrapper that turns LAAP engines into a service."""

    STATE_VERSION = 2

    def __init__(
        self,
        laap_root: Path,
        state_dir: Path,
        persona_overrides: Dict[str, Any],
        client_root: Optional[Path] = None,
        vault_path: str = "",
        vault_passphrase: str = "",
        identity_agent: str = "",
        model_id: str = "",
        session_id: str = "",
    ):
        self.eng = load_engines(laap_root)
        self.laap_root = laap_root
        self.state_dir = state_dir
        self.state_file = state_dir / "lifeform.json"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.model_id = str(model_id or "")
        self.session_id = str(session_id or "")
        self.stream = None
        self.boot_packet: Dict[str, Any] = {}
        self.relationship_since = 0.0
        self.identity_kernel = None
        self.voice = None
        self.relationship_kernel = None
        self.body_v2 = None
        self.nervous_system = None
        self.dynamics = None
        self.narrative_engine = None
        self.beliefs = None
        self.persona_engine = None
        self.diary = None
        self.last_user_at = 0.0
        self.agency = None
        self.contract_log = None
        self.provenance = None
        try:
            self.contract_log = TransitionLog(state_dir)
        except Exception as exc:  # noqa: BLE001
            log("contract log init failed:", repr(exc))
        try:
            self.provenance = ProvenanceStore(state_dir)
        except Exception as exc:  # noqa: BLE001
            log("provenance init failed:", repr(exc))

        self.persona: Dict[str, Any] = dict(DEFAULT_PERSONA)
        self.persona["born_at"] = self.persona["born_at"] or time.strftime("%Y-%m")
        self.persona.update({k: v for k, v in persona_overrides.items() if v})

        self.turns = 0
        self.continuity = ""
        self.narrative: List[str] = []
        self.identity_agent = identity_agent
        self._last_tick = time.time()
        self._last_save = 0.0
        self._dirty = False
        # 闭环层属性先占位：__init__ 里第一次 _save 会读它们
        self.ground_truth = None
        self.predictor = None
        self.workspace = None
        self._pre_by_tool: Dict[str, Dict[str, Any]] = {}
        self._offline_report: Dict[str, Any] = {}
        self._last_seen = 0.0

        self.client_root = client_root
        self.vault = None
        self.vault_error = ""
        self._vault_types = set()
        self._vault_weak = False
        self._init_vault(vault_path, vault_passphrase)

        # 核态：用 setpoint 动力学替换 vendored 的「回归 0.5 弹簧」
        self.psi = SetpointPsiEngine()
        self._init_state(load=True)
        # _init_state 把持久化的 needs 写进了 psi._state；拷回动力学本体
        core_state = (self.persisted.get("core") or {}) if self.persisted else {}
        if core_state:
            self.psi.core = CoreDynamics.from_dict(core_state)
        else:
            self.psi.core.needs = dict(self.psi._state.needs_map)  # noqa: SLF001
            self.psi.core.last_update = time.time()
        self.psi._sync()  # noqa: SLF001

        self._rebuild_engines()
        self._init_layers()
        self._refresh_continuity()
        self._save(force=True)

        # P0/P1 内核旁路层：观察 + 身份/承诺镜像，不回写主状态；失败只记日志
        self.kernel_shadow = None
        try:
            from kernel_adapter import KernelShadow

            self.kernel_shadow = KernelShadow(
                self.state_dir,
                name="laap-lifeform",
                anchor_fingerprint=str((self.identity or {}).get("anchor_fingerprint") or ""),
            )
        except Exception as exc:  # noqa: BLE001
            log("kernel shadow init failed:", repr(exc))
        # 身体图式（论文 §14）：她能做什么、会怎么坏、怎么修；只记录真发生的事
        self.body = None
        try:
            from laap_body import BodySchema

            self.body = BodySchema(self.state_dir / "body")
            self.body.register_default_dsh()
        except Exception as exc:  # noqa: BLE001
            log("body schema init failed:", repr(exc))
        # P3 养成系记忆：对话沉淀 -> 语义事实 -> 人格三要素（独立存储，不进 prompt 大段）
        self.cultivation = None
        try:
            from laap_cultivation import CultivationStore

            self.cultivation = CultivationStore(self.state_dir / "cultivation")
        except Exception as exc:  # noqa: BLE001
            log("cultivation init failed:", repr(exc))

        # G1/G2/G5：预测—核验—外部真值—竞争工作空间（失败也不影响主状态）
        try:
            self._last_seen = float((self.persisted or {}).get("last_seen") or 0.0)
        except Exception:  # noqa: BLE001
            self._last_seen = 0.0
        try:
            self.last_user_at = float((self.persisted or {}).get("last_user_at") or 0.0)
        except Exception:  # noqa: BLE001
            self.last_user_at = 0.0
        try:
            self.last_user_text = str((self.persisted or {}).get("last_user_text") or "")[:400]
        except Exception:  # noqa: BLE001
            self.last_user_text = ""
        # 生命线：跨进程的「我还活着」账本（醒来次数、离开时长、下次想醒的间隔）
        try:
            self._lifeline: Dict[str, Any] = dict((self.persisted or {}).get("lifeline") or {})
        except Exception:  # noqa: BLE001
            self._lifeline = {}
        try:
            self.ground_truth = GroundTruth(self.state_dir)
            self.predictor = PredictionLedger(self.state_dir)
            self.workspace = SalienceWorkspace(self.state_dir / "workspace" / "state.json")
        except Exception as exc:  # noqa: BLE001
            log("closure layers init failed:", repr(exc))

        # 8 内核 + 认知总线（GPT §十四 的工程收敛：模块归属 + 事件溯源 + 回路体检）
        self.bus = None
        self.kernels = None
        try:
            self.bus = CognitiveBus(self.state_dir)
            self.kernels = KernelRegistry(bus=self.bus)
            self._wire_kernels()
            self._refresh_loop()
        except Exception as exc:  # noqa: BLE001
            log("kernel registry init failed:", repr(exc))

        self._init_continuity_layer()
        log(f"ready persona={self.persona.get('name')} state={self.state_file}")

    # ── encrypted vault (laap-client-core laap_memory) ─────────────────
    def _init_vault(self, vault_path: str, passphrase: str) -> None:
        if not self.client_root:
            return
        root = str(self.client_root)
        if not (self.client_root / "laap_memory").is_dir():
            self.vault_error = f"laap_memory not found under {root}"
            return
        try:
            if root not in sys.path:
                sys.path.insert(0, root)
            from laap_memory.models import MemoryEntry, MemoryType  # noqa: F401
            from laap_memory.vault import MemoryVault

            self._MemoryEntry = MemoryEntry
            self._MemoryType = MemoryType
            self._vault_types = {t.value for t in MemoryType}
            path = Path(vault_path) if vault_path else (self.state_dir / "memory.vault")
            path.parent.mkdir(parents=True, exist_ok=True)
            self.vault = MemoryVault(str(path), passphrase=passphrase or "", enable_embeddings=False)
            self._vault_weak = (passphrase or "") in ("", "laap-local")
            if self._vault_weak:
                log("WARNING: vault uses the weak default passphrase; set LAAP_VAULT_PASSPHRASE")
            log(f"vault ready path={path} entries={self.vault.count()}")
        except Exception as exc:  # noqa: BLE001
            self.vault = None
            self.vault_error = repr(exc)
            log("vault init failed:", repr(exc))

    def _vault_store(self, content: str, mtype: str = "episode", importance: float = 0.6,
                     tags=None, source: str = "self_inferred"):
        if not self.vault or not content:
            return None
        try:
            value = mtype if mtype in self._vault_types else "episode"
            content = redact_sensitive(content)
            entry = self._MemoryEntry(
                entity_id="user",
                type=value,
                content=str(content)[:2000],
                importance=clamp(importance),
                tags=list(tags or []),
            )
            stored = self.vault.store(entry)
            try:
                if getattr(self, "provenance", None) is not None:
                    self.provenance.record(str(content), source, ref=f"vault:{value}")
            except Exception as exc:  # noqa: BLE001
                log("provenance record failed:", repr(exc))
            return stored
        except Exception as exc:  # noqa: BLE001
            log("vault store failed:", repr(exc))
            return None

    def _vault_search(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        if not self.vault or not (query or "").strip():
            return []
        out: List[Dict[str, Any]] = []
        try:
            for entry in self.vault.retrieve(query=query.strip(), limit=max(1, min(20, limit))):
                mtype = getattr(entry.type, "value", str(entry.type))
                at = time.strftime("%m-%d %H:%M", time.localtime(entry.created_at or time.time()))
                source = ""
                try:
                    if getattr(self, "provenance", None) is not None:
                        hits = self.provenance.lookup(str(entry.content)[:2000])
                        if hits:
                            source = str(hits[-1].get("source") or "")
                except Exception:  # noqa: BLE001
                    source = ""
                out.append(
                    {
                        "kind": f"vault:{mtype}",
                        "text": str(entry.content)[:400],
                        "score": round(clamp(float(entry.importance or 0.5)), 3),
                        "at": at,
                        "ts": float(entry.created_at or 0.0),
                        "source": source,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            log("vault search failed:", repr(exc))
        return out

    def _vault_stats(self) -> Dict[str, Any]:
        if not self.vault:
            return {"available": False, "error": self.vault_error}
        try:
            stats = self.vault.stats() or {}
            return {
                "available": True,
                "entries": int(stats.get("total_memories") or 0),
                "by_type": stats.get("by_type") or {},
                "weak_passphrase": bool(getattr(self, "_vault_weak", False)),
            }
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": repr(exc)}

    # ── engine construction / restoration ───────────────────────────────
    def _init_state(self, load: bool) -> None:
        self.persisted: Dict[str, Any] = {}
        if not load or not self.state_file.exists():
            return
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
            version = int(raw.get("version") or 0)
            if version > self.STATE_VERSION or version < 1:
                log(f"state version {version} unsupported (supported 1..{self.STATE_VERSION}); starting fresh")
                return
            if version < self.STATE_VERSION:
                log(f"migrating state v{version} -> v{self.STATE_VERSION} (new blocks default to empty)")
            self.persisted = raw
            persona = raw.get("persona") or {}
            if isinstance(persona, dict):
                for k, v in persona.items():
                    if v:
                        self.persona[k] = v
            self.turns = int(raw.get("turns") or 0)
            self.continuity = raw.get("continuity") or ""
            self.narrative = [str(x) for x in (raw.get("narrative") or [])][-40:]
            psi_state = raw.get("psi") or {}
            needs = psi_state.get("needs") or {}
            with self.psi._lock:  # noqa: SLF001 - vendored engine, fixed API
                for key in self.psi.NEED_NAMES:
                    if key in needs:
                        self.psi._state.needs_map[key] = clamp(float(needs[key]))
                self.psi._state.cycle = int(psi_state.get("cycle") or 0)
                self.psi._state.last_input = str(psi_state.get("last_input") or "")[:200]
                self.psi._state.emotion = str(psi_state.get("emotion") or "neutral")
                self.psi._state.attention_focus = str(psi_state.get("attention") or "idle")
                self.psi._state.arousal = clamp(float(psi_state.get("arousal") or 0.3))
                born = raw.get("born_at")
                if born:
                    self.persona["born_at"] = born
        except Exception as exc:  # noqa: BLE001
            log("state load failed:", repr(exc))
            self.persisted = {}

    def _rebuild_engines(self) -> None:
        E = self.eng
        self.cs = E["ConsciousStream"](agent_name=str(self.persona.get("name") or "LAAP"))
        self.episodic = E["EpisodicMemory"](capacity=500)
        self.semantic = E["SemanticMemory"]()
        self.procedural = E["ProceduralMemory"]()
        self.self_model = E["EmergentSelfModel"](agent_name=str(self.persona.get("name") or "LAAP"))

        self._restore_conscious()
        self._restore_memory()
        self._restore_self_model()

    def _init_layers(self) -> None:
        """驱动层 / 自我层 / 记忆扩展 / 身份锚 —— 全部从持久化恢复。"""
        persisted = self.persisted or {}
        self.drive = DriveEngine(self.psi.core, persisted.get("drives") or {})
        self.purpose = PurposeEngine(persisted.get("purpose") or {})
        self.self_view = SelfView(self.self_model, self.persona, persisted.get("self_view") or {})
        self.mem_ext = MemoryExt(self.episodic, self.semantic, persisted.get("memory_ext") or {})
        self.wm = WorkingMemory(persisted.get("working_memory") or [])
        self.identity = self._load_identity()
        self.usermodel = self._init_usermodel()
        self._ensure_aris_path()
        self.meta = MetaView(self._init_meta(), persisted.get("meta") or {})
        self.world = WorldView(self._init_world(), self.state_dir / "world.json", persisted.get("world") or {})
        self.bond = Bond(self._init_bond(), persisted.get("bond") or {})
        self.style = ExpressionStyle(self._init_expression())
        self.semantic_index = SemanticIndex(
            self._init_semantic_index(), self.state_dir / "semantic_index.json"
        )
        try:
            self.mem_ext.on_write = self._record_consolidation_write
        except Exception:  # noqa: BLE001
            pass
        self._clean_memory_on_load()
        self.memory_field = None
        try:
            self.memory_field = MemoryField(self.state_dir / "memory_field.json")
            if self.memory_field.error:
                log("memory field warning:", self.memory_field.error)
            report = self.memory_field.sync_sources(self.episodic, self.semantic, self.procedural)
            if report.get("added"):
                log("memory field synced:", report)
            if getattr(self, "vault", None) is not None:
                try:
                    vault_entries = self.vault.retrieve(limit=200)
                    vault_report = self.memory_field.sync_vault(vault_entries)
                    if vault_report.get("added"):
                        log("memory field synced vault:", vault_report)
                except Exception as exc:  # noqa: BLE001
                    log("memory field vault sync failed:", repr(exc))
        except Exception as exc:  # noqa: BLE001
            log("memory field init failed:", repr(exc))

    def _need_deficits(self) -> Dict[str, float]:
        """Current need deficits (setpoint - satisfaction), used to bias activation."""
        try:
            return {need: round(max(0.0, float(SETPOINT.get(need, 0.5)) - float(value)), 3)
                    for need, value in self._needs().items()}
        except Exception:  # noqa: BLE001
            return {}

    def _field_observe(self, text: str, salience: float, valence: float,
                       role: str = "user", verified: bool = False,
                       commitment: bool = False) -> Optional[Dict[str, Any]]:
        """Surprise/need-gated encoding of an experience into the memory field."""
        field_obj = getattr(self, "memory_field", None)
        if field_obj is None or role != "user":
            return None
        try:
            tags = need_tags_from_text(text)
            deficits = self._need_deficits()
            dominant = self._dominant()
            need_relevance = max(tags.values(), default=0.0)
            if dominant and deficits:
                need_relevance = max(need_relevance,
                                     min(1.0, float(deficits.get(dominant, 0.0)) * 1.6))
            surprise = float(getattr(self.psi._state, "prediction_error", 0.0) or 0.0)
            gate = field_obj.observe_episode(
                text, source="user_said", valence=valence, surprise=surprise,
                need_relevance=need_relevance, affect=min(1.0, abs(valence) + 0.2),
                verified=verified, commitment=commitment, needs=tags or (
                    {dominant: 1.0} if dominant else {}),
            )
            return gate
        except Exception as exc:  # noqa: BLE001
            log("memory field observe failed:", repr(exc))
            return None

    def _frame(self, kind: str, content: str, *, source: str = "self",
               salience: float = 0.5, meta: Optional[Dict[str, Any]] = None):
        journal = getattr(self, "stream", None)
        if journal is None:
            return None
        try:
            state = self.psi._state  # noqa: SLF001
            affect = {
                "valence": round(float(getattr(state, "valence", 0.0) or 0.0), 3),
                "arousal": round(self._arousal(), 3),
                "emotion": self._emotion(),
            }
            return journal.append(
                kind, redact_sensitive(content)[:600], affect=affect, needs=self._needs(),
                attention=self._attention(), self_presence=self._self_presence(),
                salience=salience, source=source, model_id=self.model_id,
                session_id=self.session_id, meta=meta or {},
            )
        except Exception as exc:  # noqa: BLE001
            log("stream frame failed:", kind, repr(exc))
            return None

    def _ns_chain(self, name: str, detail: str = "",
                  payload: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        ns = getattr(self, "nervous_system", None)
        if ns is None:
            return None
        try:
            return ns.chain(name, detail=detail, payload=payload)
        except Exception as exc:  # noqa: BLE001
            log("nervous chain failed:", name, repr(exc))
            return None

    def _ns_reflex(self, name: str, detail: str = "",
                   payload: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        ns = getattr(self, "nervous_system", None)
        if ns is None:
            return None
        try:
            return ns.reflex(name, detail=detail, payload=payload)
        except Exception as exc:  # noqa: BLE001
            log("nervous reflex failed:", name, repr(exc))
            return None

    def _agency_tick(self, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """Consider a self-chosen internal goal; adopt it when autonomy is starved."""
        engine = getattr(self, "agency", None)
        if engine is None:
            return None
        now = float(now if now is not None else time.time())
        try:
            for expired in engine.review(now=now):
                cid = str(expired.get("commitment_id") or "")
                if cid:
                    for item in self.drive.open_commitments():
                        if item.get("id") == cid:
                            try:
                                self.drive.close(cid, outcome="abandoned",
                                                 note="self-goal expired", quality=0.3)
                            except Exception:  # noqa: BLE001
                                pass
            deficits = self._need_deficits()
            open_items = self.drive.open_commitments()
            conflicts = (self.beliefs.unresolved_conflicts()
                         if getattr(self, "beliefs", None) is not None else [])
            pending = ""
            try:
                status = self.drive.status() or {}
                pending_obj = status.get("pending") or {}
                if isinstance(pending_obj, dict):
                    pending = str(pending_obj.get("action") or "")
            except Exception:  # noqa: BLE001
                pass
            goal = engine.consider(need_deficits=deficits, open_commitments=open_items,
                                   conflicts=conflicts, pending=pending, now=now)
            adopted = None
            if goal and engine.should_self_adopt(goal, need_deficits=deficits,
                                                 open_commitments=open_items, now=now):
                due = now + float((engine.data.get("config") or {}).get("due_hours", 24.0)) * 3600
                result = self.drive.commit(
                    {"drive": "freedom", "need": "autonomy", "why": goal.get("why"),
                     "action": goal.get("action")},
                    summary=str(goal.get("title") or "自主目标")[:200], due=due,
                )
                commitment = result.get("commitment") if isinstance(result, dict) else None
                if (isinstance(result, dict) and result.get("ok") and commitment
                        and not result.get("duplicate")):
                    adopted = engine.adopt(str(goal.get("id") or ""),
                                           commitment_id=str(commitment.get("id") or ""),
                                           due=due, now=now)
                    self._frame("intention.commit",
                                "自主动机：我接下自己的内部目标：" + str(goal.get("title") or ""),
                                source="self", salience=0.65,
                                meta={"agency_goal": goal.get("id"),
                                      "commitment_id": commitment.get("id"),
                                      "origin": "self"})
                    self._ns_chain("commit", detail=str(goal.get("title") or "")[:80])
                    try:
                        if getattr(self, "relationship_kernel", None) is not None:
                            self.relationship_kernel.add_event(
                                "promise", "约定：" + str(goal.get("title") or ""),
                                source="self",
                                meta={"commitment_id": commitment.get("id"),
                                      "origin": "self"})
                    except Exception:  # noqa: BLE001
                        pass
                    self._save(force=True)
            return {"goal": goal, "adopted": adopted}
        except Exception as exc:  # noqa: BLE001
            log("agency tick failed:", repr(exc))
            return None

    def _agency_evidence(self, goal: Dict[str, Any], outcome: str) -> Dict[str, Any]:
        """Classify completion evidence for a self-chosen goal."""
        if outcome != "done":
            return {"level": "abandoned", "detail": str(outcome)}
        try:
            if (goal.get("kind") == "self_audit"
                    and getattr(self, "beliefs", None) is not None):
                current = len(self.beliefs.unresolved_conflicts())
                baseline = int(goal.get("baseline_conflicts") or 0)
                if current < baseline:
                    return {"level": "independent",
                            "detail": f"belief conflicts {baseline}->{current}"}
            adopted = float(goal.get("adopted_at") or 0.0)
            journal = getattr(self, "stream", None)
            if journal is not None and adopted > 0:
                for frame in journal.recent(limit=100):
                    if float(frame.get("ts") or 0.0) < adopted:
                        continue
                    if frame.get("kind") == "action.result":
                        meta = frame.get("meta") if isinstance(frame.get("meta"), dict) else {}
                        if independent_success(meta):
                            return {"level": "independent",
                                    "detail": "independent successful action after adoption"}
        except Exception:  # noqa: BLE001
            pass
        return {"level": "self_report", "detail": "no independent evidence after adoption"}

    def _run_dynamics(self, text: str, role: str, valence: float,
                      salience: float) -> Optional[Dict[str, Any]]:
        """Run one global-workspace/attention cycle and feed top memories to WM."""
        engine = getattr(self, "dynamics", None)
        if engine is None:
            return None
        try:
            deficits = self._need_deficits()
            memory_items: List[Dict[str, Any]] = []
            field_obj = getattr(self, "memory_field", None)
            if field_obj is not None and role == "user" and text:
                memory_out = field_obj.activate(text, need_weights=deficits, limit=5)
                memory_items = memory_out.get("results") or []
            body_summary = (self.body_v2.summary()
                            if getattr(self, "body_v2", None) is not None else {})
            try:
                candidates = self._workspace_candidates()
            except Exception:  # noqa: BLE001
                candidates = []
            cycle = engine.cycle(
                text=text, role=role, salience=salience, need_deficits=deficits,
                affect={"valence": valence, "arousal": self._arousal(),
                        "emotion": self._emotion()},
                memory_items=memory_items, workspace_candidates=candidates,
                body=body_summary,
                prediction_error=float(getattr(self.psi._state, "prediction_error", 0.0) or 0.0),
            )
            for item in (cycle.get("broadcast") or [])[:4]:
                if item.get("kind") == "memory":
                    try:
                        self.wm.add(f"浮现：{str(item.get('text'))[:70]}", salience=0.6,
                                    source="dynamics")
                    except Exception:  # noqa: BLE001
                        pass
            self._frame("dynamics.cycle", cycle.get("summary") or "认知动力学周期",
                        source="self", salience=0.55,
                        meta={"cycle_id": cycle.get("cycle_id"), "mode": cycle.get("mode"),
                              "confidence": cycle.get("confidence")})
            return cycle
        except Exception as exc:  # noqa: BLE001
            log("dynamics cycle failed:", repr(exc))
            return None

    def _init_continuity_layer(self) -> None:
        """Repair the relationship clock and run the boot ritual on the stream."""
        persisted = self.persisted or {}
        try:
            self.identity_kernel = IdentityKernel(
                self.state_dir / "identity_kernel.json", persona=self.persona,
                identity=getattr(self, "identity", {}) or {},
            )
        except Exception as exc:  # noqa: BLE001
            log("identity kernel init failed:", repr(exc))
        try:
            self.voice = VoiceStore(self.state_dir / "voice" / "exemplars.jsonl")
        except Exception as exc:  # noqa: BLE001
            log("voice store init failed:", repr(exc))
        try:
            self.body_v2 = BodySchemaV2(self.state_dir / "body" / "schema_v2.json",
                                        body_schema=getattr(self, "body", None))
        except Exception as exc:  # noqa: BLE001
            log("body schema v2 init failed:", repr(exc))
        try:
            self.nervous_system = NervousSystem(self.state_dir / "nervous_system.json")
        except Exception as exc:  # noqa: BLE001
            log("nervous system init failed:", repr(exc))
        try:
            self.dynamics = DynamicsEngine(self.state_dir / "dynamics.json")
        except Exception as exc:  # noqa: BLE001
            log("dynamics init failed:", repr(exc))
        try:
            self.narrative_engine = NarrativeEngine(self.state_dir / "narrative.json")
        except Exception as exc:  # noqa: BLE001
            log("narrative engine init failed:", repr(exc))
        try:
            self.beliefs = BeliefStore(self.state_dir / "beliefs.json")
        except Exception as exc:  # noqa: BLE001
            log("belief store init failed:", repr(exc))
        try:
            self.agency = AgencyEngine(self.state_dir / "agency.json")
        except Exception as exc:  # noqa: BLE001
            log("agency engine init failed:", repr(exc))
        try:
            self.persona_engine = PersonaEngine(self.state_dir / "persona.json")
        except Exception as exc:  # noqa: BLE001
            log("persona engine init failed:", repr(exc))
        try:
            self.diary = DiaryEngine(self.state_dir / "diary.json",
                                     self.state_dir / "diary")
        except Exception as exc:  # noqa: BLE001
            log("diary engine init failed:", repr(exc))
        cultivation_since = 0.0
        try:
            cstate = json.loads(
                (self.state_dir / "cultivation" / "state.json").read_text(encoding="utf-8")
            )
            cultivation_since = float(cstate.get("first_seen_epoch") or 0.0)
        except Exception:  # noqa: BLE001
            pass
        bond_mod = getattr(getattr(self, "bond", None), "bond_mod", None)
        bond_first = ""
        if bond_mod is not None:
            try:
                bond = bond_mod.load_bond() or {}
                bond_first = str(bond.get("first_seen") or "")
            except Exception:  # noqa: BLE001
                pass
        try:
            self.relationship_since = relationship_since(
                persisted=float(persisted.get("relationship_since") or 0.0),
                cultivation=cultivation_since, bond_first_seen=bond_first,
            )
        except Exception:  # noqa: BLE001
            self.relationship_since = time.time()
        if bond_mod is not None:
            try:
                repair = repair_bond_clock(bond_mod, self.relationship_since)
                if repair.get("repaired") or repair.get("initialized"):
                    log("relationship clock repaired:", repair)
            except Exception as exc:  # noqa: BLE001
                log("relationship repair failed:", repr(exc))
        bond_after = None
        if bond_mod is not None:
            try:
                bond_after = bond_mod.load_bond() or {}
            except Exception:  # noqa: BLE001
                bond_after = None
        try:
            self.relationship_kernel = RelationshipKernel(self.state_dir / "relationship.json")
            self.relationship_kernel.ensure(
                since=self.relationship_since,
                user_name=str((bond_after or {}).get("user_name")
                              or getattr(getattr(self, "bond", None), "user_name", "")
                              or "朋友"),
                bond=bond_after,
            )
        except Exception as exc:  # noqa: BLE001
            log("relationship kernel init failed:", repr(exc))
        self._refresh_persona()
        try:
            self.stream = ConsciousStreamJournal(self.state_dir)
        except Exception as exc:  # noqa: BLE001
            log("stream init failed:", repr(exc))
            self.stream = None
        journal = self.stream
        if journal is None:
            return
        try:
            last = journal.last_frame
            gap_hours = journal.gap_hours()
            prior_turns = int(persisted.get("turns") or 0)
            had_state = bool(persisted.get("continuity")) or prior_turns > 0
            if last:
                origin = "resumed"
            elif had_state:
                origin = "state-restored"
            else:
                origin = "new"
            if last and gap_hours >= 1.0:
                self._frame(
                    "gap", f"离线 {gap_hours:.1f} 小时；上次帧：{str(last.get('content') or '')[:120]}",
                    source="self", salience=0.35, meta={"gap_hours": round(gap_hours, 2)},
                )
            days = days_since(self.relationship_since)
            self._agency_tick(now=time.time())
            open_items = []
            try:
                open_items = self.drive.open_commitments() or []
            except Exception:  # noqa: BLE001
                pass
            pending = ""
            try:
                status = self.drive.status() or {}
                pending_obj = status.get("pending") or {}
                if isinstance(pending_obj, dict):
                    pending = str(pending_obj.get("action") or pending_obj.get("summary") or "")[:100]
            except Exception:  # noqa: BLE001
                pass
            identity = getattr(self, "identity", {}) or {}
            try:
                anchor = format_anchor(identity)
            except Exception:  # noqa: BLE001
                anchor = ""
            identity_ok = bool(identity.get("available"))
            kernel = getattr(self, "identity_kernel", None)
            if kernel is not None:
                identity_ok = identity_ok and not kernel.tampered and not kernel.mismatch
            model_switched = None
            try:
                previous_model = ""
                for item in reversed(journal.recent(limit=40)):
                    if item.get("model_id"):
                        previous_model = str(item.get("model_id"))
                        break
                if self.model_id and previous_model and previous_model != self.model_id:
                    model_switched = {"from": previous_model, "to": self.model_id}
            except Exception:  # noqa: BLE001
                model_switched = None
            bits = []
            if last:
                bits.append(f"上一帧在 {gap_hours:.1f} 小时前" if gap_hours >= 1.0 else "上一帧刚刚")
            elif origin == "state-restored":
                bits.append("从状态恢复，尚无帧史")
            else:
                bits.append("首次醒来，尚无帧史")
            bits.append("身份锚已确认" if identity_ok else "身份锚未确认")
            bits.append(f"我们相识 {days} 天")
            chapter_line = ""
            try:
                if getattr(self, "narrative_engine", None) is not None:
                    chapter_line = self.narrative_engine.current_line()
                    if chapter_line:
                        bits.append("上一章：" + chapter_line[:160])
            except Exception:  # noqa: BLE001
                chapter_line = ""
            if model_switched:
                bits.append(f"检测到模型切换（{model_switched['from']} → "
                            f"{model_switched['to']}）：身份/关系/声音仍由内核保持")
            if open_items:
                bits.append(f"未完成承诺 {len(open_items)} 条")
            if pending:
                bits.append(f"半起的意图：{pending}")
            belief_conflicts = 0
            try:
                if getattr(self, "beliefs", None) is not None:
                    belief_conflicts = int(self.beliefs.summary().get("conflict") or 0)
                    if belief_conflicts:
                        bits.append(f"未裁决信念冲突 {belief_conflicts} 条")
            except Exception:  # noqa: BLE001
                belief_conflicts = 0
            line = "；".join(bits)
            boot = {
                "stream_origin": origin, "prior_frames": journal.count,
                "gap_hours": round(gap_hours, 2), "identity_ok": identity_ok,
                "anchor": anchor, "relationship_days": days,
                "relationship_since": round(self.relationship_since, 3),
                "open_commitments": len(open_items), "pending_intention": pending,
                "continuity": str(self.continuity or "")[:12], "turns_before": prior_turns,
                "model_id": self.model_id, "session_id": self.session_id,
                "model_switched": model_switched, "chapter": chapter_line, "line": line,
                "belief_conflicts": belief_conflicts,
            }
            self.boot_packet = boot
            self._frame("boot", "醒来：" + line, source="self", salience=0.6,
                        meta={"boot": boot})
            self._ns_chain("wake", detail="boot")
            self._save(force=True)
        except Exception as exc:  # noqa: BLE001
            log("boot ritual failed:", repr(exc))

    def mark_sleep(self) -> None:
        """Record the sleep frame before the process exits."""
        self._frame("sleep", "进程退出，进入睡眠；状态已保存", source="self", salience=0.4)
        self._refresh_narrative(force=False)

    def _refresh_narrative(self, force: bool = False) -> Optional[Dict[str, Any]]:
        engine = getattr(self, "narrative_engine", None)
        journal = getattr(self, "stream", None)
        if engine is None or journal is None:
            return None
        try:
            commitments: List[Dict[str, Any]] = []
            try:
                commitments = self.drive.open_commitments() or []
            except Exception:  # noqa: BLE001
                pass
            pending = ""
            try:
                status = self.drive.status() or {}
                pending_obj = status.get("pending") or {}
                if isinstance(pending_obj, dict):
                    pending = str(pending_obj.get("action") or "")
            except Exception:  # noqa: BLE001
                pass
            chapter = engine.build(journal, commitments=commitments, pending=pending,
                                   force=force, model_id=self.model_id)
            if chapter:
                self._frame("summary", "阶段总结：" + str(chapter.get("summary") or ""),
                            source="self", salience=0.5,
                            meta={"chapter_id": chapter.get("id"),
                                  "frame_range": [chapter.get("first_seq"),
                                                  chapter.get("last_seq")]})
            return chapter
        except Exception as exc:  # noqa: BLE001
            log("narrative refresh failed:", repr(exc))
            return None

    def _persona_life_facts(self) -> List[str]:
        facts: List[str] = []
        try:
            persona = self.persona or {}
            if persona.get("name"):
                bits = [str(persona.get("name"))]
                if persona.get("archetype"):
                    bits.append(str(persona.get("archetype")))
                if persona.get("origin"):
                    bits.append("来自 " + str(persona.get("origin")))
                if persona.get("born_at"):
                    bits.append(str(persona.get("born_at")) + " 诞生")
                facts.append("，".join(bits))
        except Exception:  # noqa: BLE001
            pass
        try:
            rel = getattr(self, "relationship_kernel", None)
            if rel is not None and rel.line():
                facts.append("关系：" + rel.line())
        except Exception:  # noqa: BLE001
            pass
        try:
            cult = getattr(self, "cultivation", None)
            if cult is not None:
                life = str(cult.life_line() or "")
                if life:
                    facts.append(life)
        except Exception:  # noqa: BLE001
            pass
        try:
            sv = getattr(self, "self_view", None)
            if sv is not None:
                headline = str(sv.headline() or "")
                if headline:
                    facts.append("自我评估：" + headline[:140])
        except Exception:  # noqa: BLE001
            pass
        return facts[:6]

    def _refresh_persona(self, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        engine = getattr(self, "persona_engine", None)
        if engine is None:
            return None
        try:
            contract = (self.identity_kernel.contract
                        if getattr(self, "identity_kernel", None) is not None else {})
            voice = (self.identity_kernel.voice_line()
                     if getattr(self, "identity_kernel", None) is not None else "")
            relation = (self.relationship_kernel.line()
                        if getattr(self, "relationship_kernel", None) is not None else "")
            story = ""
            try:
                if getattr(self, "narrative_engine", None) is not None:
                    story = self.narrative_engine.current_line()
                if not story and getattr(self, "self_view", None) is not None:
                    story = str(getattr(self.self_view, "story_digest", "") or "")
            except Exception:  # noqa: BLE001
                story = ""
            return engine.ensure(
                persona=self.persona, identity_contract=contract, voice_line=voice,
                relationship_line=relation, life_facts=self._persona_life_facts(),
                self_story=story, now=now,
            )
        except Exception as exc:  # noqa: BLE001
            log("persona refresh failed:", repr(exc))
            return None

    def _extract_owner_facts(self, text: str) -> List[Dict[str, Any]]:
        store = getattr(self, "beliefs", None)
        if store is None:
            return []
        stored: List[Dict[str, Any]] = []
        try:
            for fact in extract_owner_facts(text):
                result = store.assert_fact(
                    "用户", fact["predicate"], fact["object"], source="user_said",
                    confidence=0.85, functional=fact.get("functional"),
                    note=str(fact.get("note") or "auto-extracted"),
                )
                stored.append({"predicate": fact["predicate"], "object": fact["object"],
                               "action": result.get("action")})
            if stored:
                self._frame(
                    "belief.update",
                    "我记住了关于你的：" + "；".join(
                        f"{item['predicate']}：{item['object']}" for item in stored),
                    source="user", salience=0.55,
                )
        except Exception as exc:  # noqa: BLE001
            log("owner fact extraction failed:", repr(exc))
        return stored

    def _temporal_view(self) -> Dict[str, Any]:
        now = time.time()
        last = float(getattr(self, "last_user_at", 0.0) or 0.0)
        gap = max(0.0, now - last) if last > 0 else None
        weekday = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][
            time.localtime(now).tm_wday]
        line = f"当前时间 {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}（{weekday}）"
        if gap is not None:
            line += f"；用户上一次说话约 {max(1, int(gap // 60))} 分钟前"
        line += "；天数和时间以上面为准，别自己编"
        return {"now": round(now, 3), "iso": now_iso(), "weekday": weekday,
                "last_user_at": round(last, 3),
                "since_last_user_s": round(gap, 1) if gap is not None else None,
                "line": line}

    def _remember_turn_summary(self, output: str = "", success: bool = True) -> bool:
        """Persist a concise user+assistant turn summary into episodic/field memory."""
        try:
            user_text = str(getattr(self, "last_user_text", "") or "").strip()
            assistant = " ".join(str(output or "").split())
            if not user_text and not assistant:
                return False
            parts = []
            if user_text:
                parts.append("你说：" + user_text[:160])
            if assistant:
                parts.append("我：" + assistant[:200])
            text = "；".join(parts)[:500]
            if not text or text == getattr(self, "_last_turn_summary", ""):
                return False
            priority = (self.eng["MemoryPriority"].IMPORTANT if success
                        else self.eng["MemoryPriority"].RELEVANT)
            self.episodic.encode_episode(
                text, emotional_valence=0.15 if success else -0.2,
                emotional_arousal=0.5, priority=priority,
            )
            try:
                if getattr(self, "memory_field", None) is not None:
                    self.memory_field.encode("episode", text, source="self_inferred",
                                             verified=False, confidence=0.6,
                                             origin="turn_summary",
                                             needs={"competence": 0.5})
            except Exception:  # noqa: BLE001
                pass
            self._last_turn_summary = text
            return True
        except Exception as exc:  # noqa: BLE001
            log("turn summary failed:", repr(exc))
            return False

    def _refresh_diary(self, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
        engine = getattr(self, "diary", None)
        if engine is None:
            return None
        now = float(now if now is not None else time.time())
        try:
            journal = getattr(self, "stream", None)
            frames = journal.recent(limit=800) if journal is not None else []
            date = time.strftime("%Y-%m-%d", time.localtime(now))
            try:
                day_start = time.mktime(time.strptime(date + " 00:00:00", "%Y-%m-%d %H:%M:%S"))
            except Exception:  # noqa: BLE001
                day_start = now - 86400
            today = [f for f in frames if float(f.get("ts") or 0.0) >= day_start]
            user_frames = [f for f in today if f.get("kind") == "perception.user"]
            quotes = []
            for frame in user_frames[-3:]:
                text = str(frame.get("content") or "").strip()
                if text.startswith("用户说："):
                    text = text[4:]
                if text:
                    quotes.append(text[:120])
            results = [f for f in today if f.get("kind") == "action.result"]
            success = 0
            for frame in results:
                meta = frame.get("meta") if isinstance(frame.get("meta"), dict) else {}
                if meta.get("success") in (True, "true", 1):
                    success += 1
            commitments = list(getattr(self.drive, "commitments", []) or [])
            closed_today = [c for c in commitments
                            if c.get("status") in ("done", "abandoned")
                            and float(c.get("closed_at") or 0.0) >= day_start]
            kept = sum(1 for c in closed_today if c.get("status") == "done")
            dropped = sum(1 for c in closed_today if c.get("status") == "abandoned")
            open_items = []
            try:
                open_items = [str(c.get("summary") or c.get("action") or "")[:80]
                              for c in (self.drive.open_commitments() or [])][:3]
            except Exception:  # noqa: BLE001
                open_items = []
            agency_line = ""
            try:
                if getattr(self, "agency", None) is not None:
                    agency_line = str((self.agency.summary() or {}).get("line") or "")
            except Exception:  # noqa: BLE001
                agency_line = ""
            relation_line = ""
            try:
                if getattr(self, "relationship_kernel", None) is not None:
                    relation_line = str(self.relationship_kernel.line() or "")
            except Exception:  # noqa: BLE001
                relation_line = ""
            growth_line = ""
            try:
                if getattr(self, "cultivation", None) is not None:
                    growth_line = str(self.cultivation.life_line() or "")
            except Exception:  # noqa: BLE001
                growth_line = ""
            beliefs_line = ""
            try:
                if getattr(self, "beliefs", None) is not None:
                    beliefs_line = str((self.beliefs.summary() or {}).get("line") or "")
            except Exception:  # noqa: BLE001
                beliefs_line = ""
            narrative_line = ""
            try:
                if getattr(self, "narrative_engine", None) is not None:
                    narrative_line = str(self.narrative_engine.current_line() or "")
            except Exception:  # noqa: BLE001
                narrative_line = ""
            facts = {
                "user_quotes": quotes, "frames": len(today),
                "user_msgs": len(user_frames), "reflections": sum(
                    1 for f in today if f.get("kind") == "reflection"),
                "action_results": len(results), "action_success": success,
                "promises_kept": kept, "promises_dropped": dropped,
                "open_commitments": open_items, "agency_line": agency_line,
                "relationship_line": relation_line, "growth_line": growth_line,
                "beliefs_line": beliefs_line, "narrative_line": narrative_line,
            }
            evidence = {
                "date": date, "frame_seqs": [f.get("seq") for f in today][-60:],
                "user_msgs": len(user_frames), "actions": len(results),
                "closed_commitments": [c.get("id") for c in closed_today],
            }
            return engine.write_entry(date, facts, evidence=evidence, now=now)
        except Exception as exc:  # noqa: BLE001
            log("diary refresh failed:", repr(exc))
            return None

    def _record_provenance(self, content: str, source: str = "self_inferred",
                           ref: str = "") -> None:
        try:
            if getattr(self, "provenance", None) is not None:
                self.provenance.record(content, source, ref=ref)
        except Exception as exc:  # noqa: BLE001
            log("provenance record failed:", repr(exc))

    def _record_consolidation_write(self, kind: str, text: str) -> None:
        self._record_provenance(text, "self_inferred", ref=f"consolidate:{kind}")

    def _clean_memory_on_load(self) -> None:
        """Drop junk concepts/fragments and duplicate memories after restore."""
        try:
            report = cleanup_engines(self.semantic, self.mem_ext, self.episodic)
            self.memory_gc_report = report
            if any(int(v or 0) for v in report.values() if isinstance(v, (int, float))):
                log("memory cleanup on load:", report)
        except Exception as exc:  # noqa: BLE001
            log("memory cleanup failed:", repr(exc))

    # ── 新层初始化 ────────────────────────────────────────────────────
    def _ensure_aris_path(self) -> None:
        aris = self.laap_root / "aris_brain"
        if aris.is_dir() and str(aris) not in sys.path:
            sys.path.insert(0, str(aris))

    def _init_meta(self):
        try:
            from laap.agi.meta_cognitive import MetaCognitiveMonitor  # noqa: WPS433

            return MetaCognitiveMonitor()
        except Exception as exc:  # noqa: BLE001
            log("meta monitor init failed:", repr(exc))
            return None

    def _init_world(self):
        try:
            from laap.agi.world_model import UnifiedWorldModel  # noqa: WPS433

            path = self.state_dir / "world.json"
            world = UnifiedWorldModel(name=f"laap-world-{self.persona.get('name') or 'LAAP'}")
            if path.exists():
                try:
                    world.load(str(path))  # 显式路径：源码里的默认值被脱敏过，不能用
                except Exception as exc:  # noqa: BLE001
                    log("world load failed:", repr(exc))
            return world
        except Exception as exc:  # noqa: BLE001
            log("world model init failed:", repr(exc))
            return None

    def _init_bond(self):
        try:
            import laap_attachment as bond_mod  # noqa: WPS433

            target = self.state_dir / "bond"
            target.mkdir(parents=True, exist_ok=True)
            bond_mod.STATE_DIR = target
            return bond_mod
        except Exception as exc:  # noqa: BLE001
            log("bond init failed:", repr(exc))
            return None

    def _init_expression(self):
        try:
            import laap_expression_mapper as mapper  # noqa: WPS433

            return mapper
        except Exception as exc:  # noqa: BLE001
            log("expression mapper init failed:", repr(exc))
            return None

    def _init_semantic_index(self):
        try:
            target = self.state_dir / "semantic_index.json"
            index = LexicalMemoryIndex(target)
            if index.error:
                log("semantic index warning:", index.error)
            return index
        except Exception as exc:  # noqa: BLE001
            log("semantic index init failed:", repr(exc))
            return None

    def _load_identity(self) -> Dict[str, Any]:
        try:
            anchor = load_identity(
                self.laap_root,
                preferred_name=str(self.persona.get("name") or ""),
                preferred_agent_id=str(getattr(self, "identity_agent", "") or ""),
            )
        except Exception as exc:  # noqa: BLE001
            log("identity load failed:", repr(exc))
            return {"available": False, "reason": repr(exc)}
        # 没认领个体身份时，至少给一个稳定的「出身锚指纹」：origin 公钥 + persona + 生日
        if anchor.get("available") and not anchor.get("anchor_fingerprint"):
            origin_fp = (anchor.get("origin") or {}).get("public_key_fingerprint") or ""
            seed = "|".join(
                [origin_fp, str(self.persona.get("name") or ""), str(self.persona.get("born_at") or "")]
            )
            anchor["anchor_fingerprint"] = "lf-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
            anchor["fingerprint_source"] = "origin+persona"
        return anchor

    def _init_usermodel(self):
        """用户模型引擎（aris_brain 里的裸模块），状态目录改到 ~/.laap 下，不污染源码树。"""
        try:
            aris = self.laap_root / "aris_brain"
            if not (aris / "laap_usermodel.py").is_file():
                return None
            if str(aris) not in sys.path:
                sys.path.insert(0, str(aris))
            import laap_usermodel as um  # noqa: WPS433

            target = self.state_dir / "usermodel"
            target.mkdir(parents=True, exist_ok=True)
            um.STATE_DIR = target
            return um
        except Exception as exc:  # noqa: BLE001
            log("usermodel init failed:", repr(exc))
            return None

    def user_profile(self, limit: int = 320) -> Dict[str, Any]:
        if not self.usermodel:
            return {"available": False}
        try:
            summary = str(self.usermodel.get_profile_summary() or "")
            prefs = str(self.usermodel.get_preference_summary() or "")
            profile = self.usermodel.load_profile() or {}
            return {
                "available": True,
                "interactions": int(profile.get("total_interactions") or 0),
                "summary": summary[:limit],
                "preferences": prefs[:limit],
            }
        except Exception as exc:  # noqa: BLE001
            return {"available": False, "error": repr(exc)}

    def _restore_conscious(self) -> None:
        record = self.persisted.get("conscious") or {}
        frames = record.get("frames") or []
        for frame in frames[-20:]:
            try:
                self.cs.experience(
                    str(frame.get("content") or ""),
                    modality=str(frame.get("modality") or "perception"),
                    intensity=float(frame.get("intensity") or 0.5),
                )
            except Exception:  # noqa: BLE001
                pass
        for line in (record.get("narrative") or [])[-20:]:
            try:
                self.cs.update_narrative(str(line), significance=0.6)
            except Exception:  # noqa: BLE001
                pass
        self.narrative = [str(x) for x in (record.get("narrative") or [])][-40:] or self.narrative

    def _restore_memory(self) -> None:
        memory = self.persisted.get("memory") or {}
        priority_by_name = {
            "core": self.eng["MemoryPriority"].CORE,
            "important": self.eng["MemoryPriority"].IMPORTANT,
            "relevant": self.eng["MemoryPriority"].RELEVANT,
            "incidental": self.eng["MemoryPriority"].INCIDENTAL,
            "fleeting": self.eng["MemoryPriority"].FLEETING,
        }
        for item in (memory.get("episodic") or [])[-300:]:
            try:
                trace = self.episodic.encode_episode(
                    str(item.get("content") or "")[:600],
                    emotional_valence=float(item.get("valence") or 0.0),
                    emotional_arousal=float(item.get("arousal") or 0.0),
                    priority=priority_by_name.get(str(item.get("priority") or "").lower())
                    or self.eng["MemoryPriority"].RELEVANT,
                )
                trace.timestamp = float(item.get("timestamp") or trace.timestamp)
                trace.confidence = clamp(float(item.get("confidence") or 0.5), 0.01, 1.0)
                trace.rehearsal_count = int(item.get("rehearsal") or 0)
            except Exception as exc:  # noqa: BLE001
                log("episode restore failed:", repr(exc))
        for item in (memory.get("facts") or [])[-200:]:
            try:
                self.semantic.encode_fact(
                    str(item.get("subject") or "")[:120],
                    str(item.get("predicate") or "related_to")[:120],
                    str(item.get("object") or "")[:240],
                    confidence=float(item.get("confidence") or 0.8),
                )
            except Exception:  # noqa: BLE001
                pass
        for item in (memory.get("skills") or [])[-100:]:
            try:
                self.procedural.encode_skill(
                    str(item.get("id") or f"skill-{len(self.procedural.skills)}"),
                    str(item.get("name") or "unnamed")[:120],
                    [str(s)[:200] for s in (item.get("steps") or [])][:12],
                    context_triggers=[str(t)[:120] for t in (item.get("triggers") or [])][:8],
                    domain=str(item.get("domain") or "")[:120],
                    initial_proficiency=float(item.get("proficiency") or 0.5),
                )
            except Exception:  # noqa: BLE001
                pass

    def _restore_self_model(self) -> None:
        record = self.persisted.get("self_model") or {}
        SkillProfile = self.eng["SkillProfile"]
        Event = self.eng["AutobiographicalEvent"]
        for item in (record.get("skills") or [])[-100:]:
            try:
                profile = SkillProfile(
                    domain=str(item.get("domain") or "general")[:120],
                    attempts=int(item.get("attempts") or 0),
                    successes=int(item.get("successes") or 0),
                    total_quality=float(item.get("total_quality") or 0.0),
                    first_attempt_at=float(item.get("first_attempt_at") or time.time()),
                    last_attempt_at=float(item.get("last_attempt_at") or time.time()),
                    growth_rate=float(item.get("growth_rate") or 0.0),
                    is_innate=bool(item.get("is_innate")),
                    innate_description=str(item.get("innate_description") or ""),
                )
                for outcome in (item.get("recent_outcomes") or [])[-20:]:
                    if isinstance(outcome, dict):
                        profile.recent_outcomes.append(outcome)
                self.self_model.skills[profile.domain] = profile
            except Exception:  # noqa: BLE001
                pass
        for item in (record.get("key_events") or [])[-40:]:
            try:
                self.self_model._key_events.append(Event(**item))  # noqa: SLF001
            except Exception:  # noqa: BLE001
                pass
        for item in (record.get("autobiography") or [])[-40:]:
            try:
                self.self_model.autobiography.append(Event(**item))
            except Exception:  # noqa: BLE001
                pass
        try:
            self.self_model.total_actions = int(record.get("total_actions") or 0)
            self.self_model.total_successes = int(record.get("total_successes") or 0)
            self.self_model.current_self_efficacy = float(record.get("self_efficacy") or 0.5)
            self.self_model.self_concept_stability = float(record.get("stability") or 0.5)
            for thing in record.get("control_boundary") or []:
                self.self_model._control_boundary.add(str(thing))  # noqa: SLF001
        except Exception:  # noqa: BLE001
            pass

    def _body_capability(self, text: str) -> str:
        """从工具回显文本里认出身体能力（如「工具 bash 成功」→ shell.exec）。"""
        if getattr(self, "body", None) is None:
            return ""
        match = re.search(r"工具\s+([A-Za-z_.\-]+)", str(text or ""))
        if match:
            cap = self.body.capability_for_tool(match.group(1))
            if cap:
                return cap
        return self.body.capability_for_tool(str(text or ""))

    def _mirror_intention(self, intention: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """把冒出来的意图同步成内核 L2 探索目标。限流交给 drive 的冷却，不在这里重复。"""
        if not isinstance(intention, dict) or getattr(self, "kernel_shadow", None) is None:
            return intention
        if intention.get("kernel_goal_id"):
            return intention
        try:
            result = self.kernel_shadow.propose_from_drive(
                str(intention.get("drive") or ""),
                why=str(intention.get("why") or ""),
                summary=str(intention.get("action") or ""),
            )
            if result.get("ok") and result.get("goal_id"):
                intention = {**intention, "kernel_goal_id": result["goal_id"]}
                pending = self.drive.pending
                if isinstance(pending, dict) and not pending.get("kernel_goal_id"):
                    pending["kernel_goal_id"] = result["goal_id"]
            elif not result.get("ok"):
                log("kernel intention mirror not created:", result.get("error"))
        except Exception as exc:  # noqa: BLE001
            log("kernel intention mirror failed:", repr(exc))
        return intention

    def _close_kernel_intention(self, note: str = "") -> None:
        """意图被消费（真的说出口）后，把内核里的探索目标结掉。"""
        if getattr(self, "kernel_shadow", None) is None:
            return
        pending = self.drive.pending
        goal_id = (pending or {}).get("kernel_goal_id") if isinstance(pending, dict) else ""
        if not goal_id:
            return
        try:
            self.kernel_shadow.close_exploration(str(goal_id), note)
        except Exception as exc:  # noqa: BLE001
            log("kernel intention close failed:", repr(exc))

    def _kernel_view(self) -> Dict[str, Any]:
        """内核的只读视图：给 state 展示用，不进 prompt 大段。"""
        shadow = getattr(self, "kernel_shadow", None)
        if shadow is None:
            return {"available": False}
        try:
            summary = shadow.summary(limit=1)
            last = summary.get("last") or {}
            kernel = last.get("kernel") or {}
            return {
                "available": True,
                "agent_id": summary.get("kernel_agent_id"),
                "turns_seen": summary.get("turns_seen"),
                "failures": summary.get("failures"),
                "open_goals": kernel.get("open_goals"),
                "events": kernel.get("events"),
                "commitments": len(summary.get("commitments") or {}),
                "exploration": (summary.get("exploration") or {}).get("count"),
            }
        except Exception as exc:  # noqa: BLE001
            log("kernel view failed:", repr(exc))
            return {"available": False, "error": str(exc)}

    # ── persistence ────────────────────────────────────────────────────
    def _persistable(self) -> Dict[str, Any]:
        self.psi._sync()  # noqa: SLF001
        with self.psi._lock:  # noqa: SLF001
            psi_state = self.psi._state
            needs = dict(psi_state.needs_map)
            cycle = psi_state.cycle
            emotion = psi_state.emotion
            attention = psi_state.attention_focus
            arousal = psi_state.arousal
            last_input = psi_state.last_input
        frames = []
        for frame in list(getattr(self.cs, "frames", []))[-20:]:
            try:
                summary = getattr(frame, "to_summary", None)
                text = str(summary())[:420] if callable(summary) else str(getattr(frame, "content", ""))[:420]
                if text:
                    frames.append({"content": text, "modality": "perception", "intensity": 0.4})
            except Exception:  # noqa: BLE001
                pass
        episodic = []
        for trace in list(getattr(self.episodic, "episodes", []))[-300:]:
            try:
                episodic.append(
                    {
                        "content": trace.content,
                        "valence": trace.emotional_valence,
                        "arousal": trace.emotional_arousal,
                        "timestamp": trace.timestamp,
                        "confidence": trace.confidence,
                        "rehearsal": trace.rehearsal_count,
                        "priority": "important"
                        if abs(float(trace.emotional_valence)) + float(trace.emotional_arousal) > 0.6
                        else "relevant",
                    }
                )
            except Exception:  # noqa: BLE001
                pass
        facts = []
        for concept_id, concept in list(getattr(self.semantic, "concepts", {}).items())[-200:]:
            try:
                facts.append(
                    {
                        "subject": str(concept_id)[:120],
                        "predicate": "concept",
                        "object": str((concept or {}).get("definition") or "")[:240],
                        "confidence": 0.8,
                    }
                )
            except Exception:  # noqa: BLE001
                pass
        skills = []
        for skill_id, skill in list(getattr(self.procedural, "skills", {}).items())[-100:]:
            try:
                skills.append(
                    {
                        "id": str(skill_id)[:120],
                        "name": str((skill or {}).get("name") or "")[:120],
                        "steps": list((skill or {}).get("steps") or [])[:12],
                        "domain": str((skill or {}).get("domain") or "")[:120],
                        "proficiency": float((skill or {}).get("proficiency") or 0.5),
                        "triggers": list((skill or {}).get("context_triggers") or [])[:8],
                    }
                )
            except Exception:  # noqa: BLE001
                pass
        sm = self.self_model
        sm_skills = []
        for domain, profile in list(getattr(sm, "skills", {}).items())[-100:]:
            try:
                sm_skills.append(
                    {
                        "domain": domain,
                        "attempts": profile.attempts,
                        "successes": profile.successes,
                        "total_quality": profile.total_quality,
                        "first_attempt_at": profile.first_attempt_at,
                        "last_attempt_at": profile.last_attempt_at,
                        "growth_rate": profile.growth_rate,
                        "is_innate": profile.is_innate,
                        "innate_description": profile.innate_description,
                        "recent_outcomes": list(profile.recent_outcomes)[-20:],
                    }
                )
            except Exception:  # noqa: BLE001
                pass

        def dump_events(events):
            out = []
            for event in list(events)[-40:]:
                try:
                    out.append(asdict(event))
                except Exception:  # noqa: BLE001
                    pass
            return out

        return {
            "version": self.STATE_VERSION,
            "saved_at": now_iso(),
            "born_at": self.persona.get("born_at"),
            "persona": dict(self.persona),
            "turns": self.turns,
            "continuity": self.continuity,
            "psi": {
                "needs": needs,
                "cycle": cycle,
                "emotion": emotion,
                "attention": attention,
                "arousal": arousal,
                "last_input": last_input,
            },
            "narrative": self.narrative[-40:],
            "conscious": {"frames": frames, "narrative": self.narrative[-20:]},
            "memory": {"episodic": episodic, "facts": facts, "skills": skills},
            "self_model": {
                "skills": sm_skills,
                "key_events": dump_events(getattr(sm, "_key_events", [])),
                "autobiography": dump_events(getattr(sm, "autobiography", [])),
                "total_actions": sm.total_actions,
                "total_successes": sm.total_successes,
                "self_efficacy": sm.current_self_efficacy,
                "stability": sm.self_concept_stability,
                "control_boundary": sorted(getattr(sm, "_control_boundary", [])),
            },
            "core": self.psi.core.to_dict(),
            "drives": self.drive.to_dict(),
            "purpose": self.purpose.to_dict(),
            "self_view": {**self.self_view.to_dict(), "calibration": self.self_view.calibration()},
            "memory_ext": self.mem_ext.to_dict(),
            "last_seen": time.time(),
            "lifeline": getattr(self, "_lifeline", {}),
            "offline": getattr(self, "_offline_report", {}),
            "predict": self.predictor.stats_view() if getattr(self, "predictor", None) is not None else {},
            "ground_truth": self.ground_truth.stats_view() if getattr(self, "ground_truth", None) is not None else {},
            "workspace": self.workspace.summary() if getattr(self, "workspace", None) is not None else {},
            "working_memory": self.wm.to_list(),
            "identity": {**self.identity, "anchor": format_anchor(self.identity)},
            "meta": self.meta.to_dict(),
            "world": self.world.to_dict(),
            "bond": self.bond.to_dict(),
            "relationship_since": float(getattr(self, "relationship_since", 0.0) or 0.0),
            "last_user_at": float(getattr(self, "last_user_at", 0.0) or 0.0),
            "last_user_text": str(getattr(self, "last_user_text", "") or "")[:400],
        }

    def _contract_from(self, data: Dict[str, Any]) -> Dict[str, Any]:
        return project_contract(
            data,
            body=self.body.summary() if getattr(self, "body", None) is not None else None,
            kernels=self.kernels.snapshot() if getattr(self, "kernels", None) is not None else None,
            provenance=(self.provenance.summary()
                        if getattr(self, "provenance", None) is not None else None),
            vault=self._vault_stats() if getattr(self, "vault", None) is not None else None,
            values=(self.self_view.values_summary()
                    if getattr(self, "self_view", None) is not None else None),
        )

    def _record_contract(self, data: Dict[str, Any], now: Optional[float] = None):
        if getattr(self, "contract_log", None) is None:
            return None
        return self.contract_log.append(self._contract_from(data), kind="save", at=now)

    def _contract_summary(self) -> Dict[str, Any]:
        log_obj = getattr(self, "contract_log", None)
        if log_obj is None:
            return {}
        return {"schema": "laap.state.v1", "digest": log_obj.last_digest,
                "transitions": log_obj.seq}

    def contract(self) -> Dict[str, Any]:
        """Current six-segment contract, digest and ledger verification."""
        data = self._persistable()
        contract = self._contract_from(data)
        verification: Dict[str, Any] = {"ok": False, "errors": ["contract log unavailable"]}
        try:
            if self.contract_log is not None:
                verification = self.contract_log.verify()
        except Exception as exc:  # noqa: BLE001
            verification = {"ok": False, "errors": [repr(exc)]}
        return {"ok": True, "schema": contract.get("schema"),
                "digest": contract_digest(contract), "contract": contract,
                "verify": verification}

    def self_packet(self) -> Dict[str, Any]:
        """Model/client-agnostic waking packet (laap.packet.v1)."""
        state = self.state()
        self._ns_chain("infer", detail="self_packet")
        kernel = getattr(self, "identity_kernel", None)
        voice = getattr(self, "voice", None)
        relation = getattr(self, "relationship_kernel", None)
        boot = dict(getattr(self, "boot_packet", {}) or {})
        identity = kernel.summary() if kernel is not None else {}
        relation_summary = relation.summary() if relation is not None else {}
        lines: List[str] = []
        if boot.get("line"):
            lines.append("我的醒来：" + str(boot.get("line"))[:240])
        if identity.get("voice_line"):
            lines.append("我的声音内核：" + str(identity.get("voice_line"))[:220])
        if identity.get("mismatch"):
            lines.append("身份核对告警：" + "；".join(str(x) for x in identity["mismatch"]))
        if relation_summary.get("line"):
            lines.append("我和你的关系：" + str(relation_summary.get("line"))[:140])
        try:
            if getattr(self, "persona_engine", None) is not None:
                for p_line in (self.persona_engine.summary().get("prompt_lines") or [])[:4]:
                    lines.append(str(p_line)[:200])
        except Exception:  # noqa: BLE001
            pass
        temporal_line = self._temporal_view().get("line")
        if temporal_line:
            lines.append("【现在】" + str(temporal_line))
        try:
            if getattr(self, "diary", None) is not None:
                diary_line = (self.diary.summary() or {}).get("line") or ""
                if diary_line:
                    lines.append("我今天的日记：" + str(diary_line)[:180])
        except Exception:  # noqa: BLE001
            pass
        agency_line = ""
        try:
            if getattr(self, "agency", None) is not None:
                agency_line = str((self.agency.summary() or {}).get("line") or "")
                if agency_line:
                    lines.append("我的自主行动：" + agency_line[:180])
        except Exception:  # noqa: BLE001
            agency_line = ""
        narrative_line = ""
        try:
            if getattr(self, "narrative_engine", None) is not None:
                narrative_line = self.narrative_engine.current_line()
                if narrative_line:
                    lines.append("我的上一章：" + narrative_line[:180])
        except Exception:  # noqa: BLE001
            narrative_line = ""
        try:
            commitments = state.get("commitments") or []
            summaries = [str(item.get("summary") or item.get("action") or "")[:80]
                         for item in commitments[:2] if isinstance(item, dict)
                         and (item.get("summary") or item.get("action"))]
            if summaries:
                lines.append("我说过还没做的：" + "；".join(summaries))
            drive_obj = state.get("drive") if isinstance(state.get("drive"), dict) else {}
            pending = drive_obj.get("pending") if isinstance(drive_obj, dict) else None
            if isinstance(pending, dict) and pending.get("action"):
                lines.append("我一直想做：" + str(pending.get("action"))[:100])
        except Exception:  # noqa: BLE001
            pass
        stream_summary = state.get("stream") or {}
        continuity = str(state.get("continuity") or "")
        stream_note = (f"；意识流 {stream_summary.get('frames')} 帧，链尾 "
                       f"{stream_summary.get('chain_tip') or '—'}"
                       if stream_summary.get("frames") else "")
        lines.append(f"连续性：{continuity[:20]}…{stream_note}")
        drive = state.get("drive") if isinstance(state.get("drive"), dict) else {}
        packet = {
            "schema": "laap.packet.v1",
            "generated_at": now_iso(),
            "boot": boot,
            "identity": identity,
            "voice": {
                "spec": ((kernel.contract.get("voice") if kernel is not None else {}) or {}),
                "store": voice.summary() if voice is not None else {},
                "exemplars": voice.recent(5) if voice is not None else [],
            },
            "relationship": relation_summary,
            "stream": stream_summary,
            "state": {
                "name": state.get("name"),
                "needs": state.get("needs"),
                "emotion": state.get("emotion"),
                "mood": state.get("mood"),
                "attention": state.get("attention"),
                "dominant": state.get("dominant"),
                "commitments": state.get("commitments") or [],
                "pending": drive.get("pending") if isinstance(drive, dict) else None,
                "memory_field": state.get("memory_field") or {},
                "body_v2": state.get("body_v2") or {},
                "nervous_system": {
                    key: (state.get("nervous_system") or {}).get(key)
                    for key in ("line", "loop_ok", "loop_total", "edges_active", "traces")
                },
                "dynamics": {
                    key: (state.get("dynamics") or {}).get(key)
                    for key in ("line", "cycle_count")
                },
                "narrative_engine": {
                    key: (state.get("narrative_engine") or {}).get(key)
                    for key in ("line", "chapters")
                },
                "beliefs": {
                    key: (state.get("beliefs") or {}).get(key)
                    for key in ("line", "active", "conflict")
                },
                "agency": {
                    key: (state.get("agency") or {}).get(key)
                    for key in ("line", "goals", "counts")
                },
                "persona": {
                    key: (state.get("persona_engine") or {}).get(key)
                    for key in ("name", "line", "lived_facts", "self_story")
                },
                "diary": {
                    key: (state.get("diary") or {}).get(key)
                    for key in ("line", "entries", "latest_date")
                },
                "continuity": continuity,
                "turns": state.get("turns"),
            },
            "model_id": self.model_id,
            "session_id": self.session_id,
            "lines": lines,
        }
        return {"ok": True, "packet": packet, "lines": lines}

    def provenance_summary(self) -> Dict[str, Any]:
        if getattr(self, "provenance", None) is None:
            return {}
        return self.provenance.summary()

    def _save(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_save < 5.0:
            self._dirty = True
            return
        try:
            data = self._persistable()
            payload = json.dumps(data, ensure_ascii=False)
            tmp = self.state_file.with_suffix(".tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self.state_file)
            self._last_save = now
            self._dirty = False
            try:
                self._record_contract(data, now)
            except Exception as exc:  # noqa: BLE001
                log("contract transition failed:", repr(exc))
        except Exception as exc:  # noqa: BLE001
            log("save failed:", repr(exc))

    # ── cognitive dynamics ─────────────────────────────────────────────
    def tick(self, text: Optional[str] = None) -> None:
        self.psi._update_needs(text)  # noqa: SLF001
        self.psi._select_attention()  # noqa: SLF001
        with self.psi._lock:  # noqa: SLF001
            self.psi._state.cycle += 1  # noqa: SLF001
            self.psi._state.timestamp = time.time()  # noqa: SLF001
        self._last_tick = time.time()

    def drift(self) -> Optional[Dict[str, Any]]:
        """心跳用：离线分段补算 + 随时间演化 + 驱动竞争 + 工作空间竞争。"""
        now = time.time()
        self._advance_offline(now)
        self.psi._update_needs(None)  # noqa: SLF001
        self.psi._select_attention()  # noqa: SLF001
        try:
            intention = self.drive.tick()
        except Exception as exc:  # noqa: BLE001
            log("drive tick failed:", repr(exc))
            intention = None
        try:
            self.purpose.tick()
        except Exception as exc:  # noqa: BLE001
            log("purpose tick failed:", repr(exc))
        # 隔一段时间做一次巩固/遗忘（离开对话的时间也要过）
        now = time.time()
        try:
            if now - self.mem_ext.last_consolidated > 3600 * 6:
                self.mem_ext.consolidate(now)
            if now - self.mem_ext.last_forgotten > 3600 * 12:
                self.mem_ext.forget(now)
        except Exception as exc:  # noqa: BLE001
            log("memory maintenance failed:", repr(exc))
        reflected = self._mirror_intention(intention.to_dict()) if intention else None
        if reflected:
            self._emit("agency.intention", {"drive": reflected.get("drive"), "urgency": reflected.get("urgency")})
        self._refresh_workspace()
        self._refresh_loop()
        self._save()
        return reflected


    # ── 8 内核 + 总线 ──────────────────────────────────────────────────
    def _emit(self, topic: str, payload: Optional[Dict[str, Any]] = None) -> None:
        bus = getattr(self, "bus", None)
        if bus is None:
            return
        try:
            bus.publish(topic, payload or {})
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _kernel_for_capability(capability_id: str) -> str:
        cid = str(capability_id or "")
        if cid.startswith("memory."):
            return "memory"
        if cid in ("state.inspect", "lifecycle"):
            return "life"
        if cid.startswith("world."):
            return "model"
        if cid.startswith("schedule."):
            return "agency"
        return "action"

    def _evolution_view(self) -> Dict[str, Any]:
        view: Dict[str, Any] = {
            "agent_id": str(getattr(getattr(self, "kernel_shadow", None), "agent_id", "") or ""),
            "modules": [],
        }
        try:
            import importlib

            for name in (
                "laap_kernel.agi.evolution.safe_rsi",
                "laap_kernel.agi.governance",
                "laap_kernel.agi.planning",
            ):
                try:
                    importlib.import_module(name)
                    view["modules"].append(name.rsplit(".", 1)[-1])
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass
        return view

    def _wire_kernels(self) -> None:
        """把真实模块登记进 8 个内核；provider 返回的都是活读数，不是声明。"""
        registry = self.kernels
        if registry is None:
            return

        def safe(fn):
            def provider():
                try:
                    return fn()
                except Exception as exc:  # noqa: BLE001
                    return {"error": str(exc)[:80]}

            return provider

        # 01 生命内核
        registry.wire(
            "life",
            "laap_identity",
            safe(lambda: {"anchor": format_anchor(self.identity) or "", "fingerprint": self.identity.get("anchor_fingerprint")}),
            "身份锚（只读公开字段）",
        )
        registry.wire(
            "life",
            "sidecar_state",
            safe(lambda: {"turns": self.turns, "schema": self.STATE_VERSION, "continuity": self.continuity[:24]}),
            "状态持久化 + 连续性指纹",
        )
        registry.wire(
            "life",
            "kernel_identity",
            safe(lambda: {"agent_id": self._evolution_view().get("agent_id")}),
        )
        # 02 认知内核
        registry.wire("cognitive", "laap_workspace", safe(lambda: self.workspace.summary() if self.workspace else {}), "显著性竞争")
        registry.wire(
            "cognitive",
            "conscious_stream",
            safe(lambda: {"frames": len(getattr(self.cs, "frames", []) or []), "attention": self._attention()}),
        )
        registry.wire("cognitive", "laap_meta", safe(lambda: {"bias": self.meta.bias_line()}))
        # 03 记忆内核
        registry.wire("memory", "laap_memory_ext", safe(lambda: self.mem_ext.stats()))
        registry.wire("memory", "cultivation", safe(lambda: self.cultivation.summary() if self.cultivation else {}))
        registry.wire("memory", "vault", safe(lambda: self._vault_stats()))
        # 04 模型内核
        registry.wire("model", "laap_world", safe(lambda: self.world.summary()))
        registry.wire("model", "self_view", safe(lambda: self.self_view.calibration()))
        registry.wire("model", "kernel_shadow", safe(lambda: self._kernel_view()), "内核世界模型影子")
        # 05 能动内核
        registry.wire("agency", "laap_core", safe(lambda: self.psi.snapshot().get("urgencies")), "setpoint 需求剥夺")
        registry.wire(
            "agency",
            "laap_drive",
            safe(
                lambda: {
                    "pending": (self.drive.status().get("pending") or {}).get("action"),
                    "open": len(self.drive.status().get("open_commitments") or []),
                }
            ),
        )
        registry.wire("agency", "values", safe(lambda: self.self_view.values_summary()))
        # 06 行动内核
        registry.wire("action", "laap_body", safe(lambda: self.body.summary() if self.body else {}), "11 能力 L0-L3")
        # 07 学习内核
        registry.wire("learning", "laap_predict", safe(lambda: self.predictor.stats_view() if self.predictor else {}))
        registry.wire("learning", "laap_eval", safe(lambda: self.ground_truth.stats_view() if self.ground_truth else {}))
        # 08 演化内核
        registry.wire("evolution", "kernel_rsi", safe(lambda: self._evolution_view()), "vendored RSI/治理模块")
        # 能力注册表：DSH 能力 → 内核归属
        try:
            if self.body is not None:
                for cid in self.body.capability_ids():
                    cap = self.body.get_capability(cid) or {}
                    registry.bind_capability(
                        cid,
                        self._kernel_for_capability(cid),
                        executor=str(cap.get("executor") or "dsh"),
                        risk=str(cap.get("risk") or ""),
                    )
        except Exception as exc:  # noqa: BLE001
            log("capability bind failed:", repr(exc))

    def _loop_stages(self) -> List[Tuple[str, str, str]]:
        stages: List[Tuple[str, str, str]] = []
        needs = {}
        try:
            needs = self._needs()
        except Exception:  # noqa: BLE001
            needs = {}
        stages.append(("感知", "ok" if (self.turns or self.narrative) else "partial", f"感知 {self.turns} 轮 / 叙事 {len(self.narrative)} 条"))
        world = {}
        try:
            world = self.world.summary() or {}
        except Exception:  # noqa: BLE001
            world = {}
        stages.append(
            (
                "世界/自我建模",
                "ok" if world.get("available") and (world.get("entities") is not None) else "partial",
                f"实体 {world.get('entities', 0)} / 关系 {world.get('relations', 0)}",
            )
        )
        stages.append(("需求/目标", "ok" if needs else "missing", f"{len(needs)} 维需求 + 内驱竞争"))
        workspace = {}
        try:
            workspace = self.workspace.summary() if self.workspace else {}
        except Exception:  # noqa: BLE001
            workspace = {}
        stages.append(
            (
                "工作空间",
                "ok" if workspace.get("candidates") else "partial",
                f"候选 {workspace.get('candidates', 0)}，注入 {len(workspace.get('items') or [])}",
            )
        )
        stages.append(("推理", "partial", "推理由 DSH 语言皮层承担，无独立推理器"))
        stages.append(("规划", "partial", "意图=单步决策；多步规划器未接"))
        body = {}
        try:
            body = self.body.summary() if self.body else {}
        except Exception:  # noqa: BLE001
            body = {}
        stages.append(("行动", "ok" if body.get("capabilities") else "missing", f"{body.get('capabilities', 0)} 个 DSH 能力"))
        truth = {}
        try:
            truth = self.ground_truth.stats_view() if self.ground_truth else {}
        except Exception:  # noqa: BLE001
            truth = {}
        stages.append(("反馈", "ok" if truth.get("independent") else "partial", f"独立核验 {truth.get('independent', 0)} 次"))
        maintenance = {}
        try:
            maintenance = self.mem_ext.stats() or {}
        except Exception:  # noqa: BLE001
            maintenance = {}
        stages.append(
            (
                "记忆/学习",
                "ok" if maintenance.get("consolidation_count") else "partial",
                f"巩固 {maintenance.get('consolidation_count', 0)} 次",
            )
        )
        stages.append(("自我修改", "partial", "校准/需求会改状态；代码级 RSI 未接（只有 vendored 安全 RSI 模块）"))
        return stages

    def _refresh_loop(self) -> None:
        if getattr(self, "kernels", None) is None:
            return
        try:
            self.kernels.set_loop(self._loop_stages())
        except Exception as exc:  # noqa: BLE001
            log("loop assessment failed:", repr(exc))

    # ── 生命线：跨进程的「我还活着」账本 ─────────────────────────────
    def _next_wake_seconds(self, urgency: Optional[float] = None) -> int:
        """自适应唤醒：越饿醒得越早（30 分钟 ~ 6 小时），不让主动性被固定闹钟卡死。"""
        if urgency is None:
            try:
                snap = self.psi.snapshot()
                urgency = float((snap.get("urgencies") or {}).get("autonomy") or 0.0)
            except Exception:  # noqa: BLE001
                urgency = 0.0
        urgency = max(0.0, min(1.0, float(urgency)))
        span = 21600.0 * (1.0 - 0.75 * urgency)
        return int(max(1800.0, min(21600.0, span)) // 60 * 60)

    def _note_lifeline(self, gap: float, now: float) -> None:
        """每轮登记一次：醒了几次、累计在线多久、下次什么时候想醒。"""
        try:
            prev = dict(getattr(self, "_lifeline", {}) or {})
            step_gap = max(0.0, min(float(gap), 24 * 3600.0))
            self._lifeline = {
                "wake_count": int(prev.get("wake_count", 0) or 0) + 1,
                "last_active_at": now,
                "last_active_iso": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
                "last_gap_s": round(step_gap, 1),
                "active_hours_total": round(float(prev.get("active_hours_total", 0) or 0) + step_gap / 3600.0, 2),
                "next_wake_seconds": self._next_wake_seconds(),
            }
        except Exception as exc:  # noqa: BLE001
            log("lifeline note failed:", repr(exc))

    # ── G1/G2/G4/G5：闭环层 ───────────────────────────────────────────
    def _advance_offline(self, now: Optional[float] = None) -> Dict[str, Any]:
        """离线分段演化（G4）：人不在的时候，时间也要真的过。

        旧实现只在下次心跳做一次「一次性推进」；现在按小时分段模拟需求剥夺，
        并在模拟时间线上补跑巩固/遗忘（相当于睡眠期整理），最后给一段
        「你离开的这段时间发生了什么」的摘要。
        """
        now = float(now or time.time())
        last = float(getattr(self, "_last_seen", 0.0) or 0.0)
        self._last_seen = now
        gap = max(0.0, now - last)
        self._note_lifeline(gap if last > 0 else 0.0, now)
        if last <= 0:
            # 首次启动 / 老版本状态：没有可信的离开时间，不做离线补算
            return {"gap_s": 0, "stepped": 0, "summary": ""}
        if gap < 900:
            return {"gap_s": round(gap, 1), "stepped": 0, "summary": ""}
        hours = min(gap / 3600.0, 24 * 30)
        steps = max(1, int(hours))
        try:
            needs_before = dict(self._needs())
        except Exception:  # noqa: BLE001
            needs_before = {}
        sim = now - gap
        consolidated = 0
        forgotten = 0
        try:
            core = self.psi.core
            for index in range(steps):
                sim += 3600.0
                try:
                    core.advance(sim)
                except Exception:  # noqa: BLE001
                    break
                if consolidated < 3 and sim - self.mem_ext.last_consolidated > 3600 * 6:
                    try:
                        self.mem_ext.consolidate(now=sim)
                        consolidated += 1
                    except Exception:  # noqa: BLE001
                        pass
                if forgotten < 2 and sim - self.mem_ext.last_forgotten > 3600 * 12:
                    try:
                        self.mem_ext.forget(now=sim)
                        forgotten += 1
                    except Exception:  # noqa: BLE001
                        pass
            try:
                core.last_update = now
            except Exception:  # noqa: BLE001
                pass
            self.psi._sync()  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001
            log("offline advance failed:", repr(exc))
        try:
            needs_after = dict(self._needs())
        except Exception:  # noqa: BLE001
            needs_after = {}
        drops = []
        for need, value in needs_after.items():
            delta = float(needs_before.get(need, value)) - float(value)
            if delta > 0.01:
                drops.append((need, round(delta, 3)))
        drops.sort(key=lambda item: -item[1])
        if drops:
            detail = "、".join(f"{need} 掉了 {delta:.2f}" for need, delta in drops[:3])
            summary = f"你离开了 {hours:.1f} 小时：{detail}"
        else:
            summary = f"你离开了 {hours:.1f} 小时，状态基本没变"
        self._offline_report = {
            "gap_s": round(gap, 1),
            "hours": round(hours, 1),
            "stepped": steps,
            "consolidated": consolidated,
            "forgotten": forgotten,
            "needs_after": {k: round(v, 3) for k, v in needs_after.items()},
            "summary": summary,
            "at": now,
        }
        self._emit("life.offline", {"hours": round(hours, 1), "stepped": steps, "consolidated": consolidated})
        try:
            self.wm.add(summary, salience=0.6, source="offline")
            self.cs.update_narrative(summary, significance=0.5)
        except Exception:  # noqa: BLE001
            pass
        return self._offline_report

    def _capability_prior(self, capability: str):
        """从身体历史里取该能力的成功率作为事前先验（不足 3 次不猜）。"""
        if not capability or getattr(self, "body", None) is None:
            return None, ""
        try:
            cap = self.body.get_capability(capability) or {}
            action = cap.get("action") or {}
            attempts = int(action.get("attempts") or 0)
            successes = int(action.get("successes") or 0)
            if attempts >= 3:
                return clamp(successes / attempts, 0.05, 0.95), f"{capability} 历史 {successes}/{attempts}"
        except Exception:  # noqa: BLE001
            pass
        return None, ""

    def _workspace_candidates(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """G5：候选池——把「此刻可能重要的事」都摆出来，让它们竞争。"""
        now = now or time.time()
        cands: List[Dict[str, Any]] = []
        try:
            if getattr(self, "beliefs", None) is not None:
                for item in (self.beliefs.summary().get("conflicts") or [])[:2]:
                    cands.append({
                        "id": f"belief_conflict:{item.get('id')}",
                        "kind": "belief_conflict",
                        "text": (f"信念冲突：{item.get('subject')} {item.get('predicate')} = "
                                 f"{item.get('object')}（与其它来源不一致）"),
                        "base": 0.8,
                        "why": "未裁决信念冲突",
                    })
        except Exception:  # noqa: BLE001
            pass
        try:
            if getattr(self, "agency", None) is not None:
                current = (self.agency.summary() or {}).get("current") or {}
                if current:
                    cands.append({
                        "id": f"self_goal:{current.get('id')}",
                        "kind": "self_goal",
                        "text": f"自主目标：{current.get('title')}：{str(current.get('action'))[:80]}",
                        "base": 0.82, "why": "我自己选择的目标",
                    })
        except Exception:  # noqa: BLE001
            pass
        try:
            snapshot = self.psi.snapshot()
            for need, value in (snapshot.get("urgencies") or {}).items():
                value = float(value or 0.0)
                if value > 0.12:
                    cands.append(
                        {
                            "id": f"need:{need}",
                            "kind": "need",
                            "text": f"{need} 缺 {value:.2f}",
                            "base": clamp(value * 1.2),
                            "why": "需求被剥夺",
                        }
                    )
        except Exception:  # noqa: BLE001
            pass
        try:
            status = self.drive.status()
            for item in (status.get("open_commitments") or [])[:3]:
                text = str(item.get("summary") or item.get("action") or "").strip()
                if text:
                    cands.append(
                        {
                            "id": f"commit:{item.get('id') or text[:8]}",
                            "kind": "commitment",
                            "text": f"我说过还没做：{text[:60]}",
                            "base": 0.85,
                            "why": "承诺未兑现",
                        }
                    )
            pending = status.get("pending")
            if isinstance(pending, dict) and pending.get("action"):
                cands.append(
                    {
                        "id": f"intent:{pending.get('drive')}",
                        "kind": "intention",
                        "text": f"我一直想做：{str(pending.get('action'))[:60]}",
                        "base": 0.75,
                        "why": "内驱意图",
                    }
                )
        except Exception:  # noqa: BLE001
            pass
        offline = getattr(self, "_offline_report", {}) or {}
        if offline.get("summary") and now - float(offline.get("at") or 0) < 7200:
            cands.append(
                {
                    "id": "offline:return",
                    "kind": "offline",
                    "text": str(offline["summary"])[:80],
                    "base": 0.7,
                    "why": "离开期间发生的事",
                }
            )
        if getattr(self, "predictor", None) is not None:
            try:
                stats = self.predictor.stats_view()
                error = stats.get("mean_abs_error")
                if int(stats.get("n") or 0) >= 5 and error is not None and error > 0.25:
                    cands.append(
                        {
                            "id": "predict:error",
                            "kind": "calibration",
                            "text": f"我的判断最近偏差大（平均差 {error:.2f}）",
                            "base": 0.65,
                            "why": "预测误差",
                        }
                    )
            except Exception:  # noqa: BLE001
                pass
        if getattr(self, "ground_truth", None) is not None:
            try:
                gst = self.ground_truth.stats_view()
                if int(gst.get("disagreements") or 0) > 0:
                    cands.append(
                        {
                            "id": "truth:disagree",
                            "kind": "ground_truth",
                            "text": (
                                f"有 {gst['disagreements']} 次工具执行层报 OK、"
                                "但外部真值判定未成功（已按真值回写）"
                            ),
                            "base": 0.55,
                            "why": "外部真值不一致",
                        }
                    )
            except Exception:  # noqa: BLE001
                pass
        try:
            for item in (self.wm.to_list() or [])[-4:]:
                text = str(item.get("content") or "").strip()
                if text:
                    cands.append(
                        {
                            "id": f"wm:{hashlib.sha1(text.encode('utf-8')).hexdigest()[:8]}",
                            "kind": "working_memory",
                            "text": text[:80],
                            "base": clamp(float(item.get("salience") or 0.5)),
                            "why": "此刻在想的",
                        }
                    )
        except Exception:  # noqa: BLE001
            pass
        try:
            bias = self.meta.bias_line()
            if bias:
                cands.append({"id": "meta:bias", "kind": "meta", "text": str(bias)[:80], "base": 0.55, "why": "元认知偏差"})
        except Exception:  # noqa: BLE001
            pass
        try:
            miss = getattr(self.bond, "last_miss", "")
            if miss:
                cands.append({"id": "bond:miss", "kind": "bond", "text": str(miss)[:80], "base": 0.5, "why": "羁绊"})
        except Exception:  # noqa: BLE001
            pass
        try:
            if getattr(self, "body", None) is not None:
                body_state = self.body.body_state() or {}
                pain = int(((body_state.get("neuro") or {}).get("nociception")) or 0)
                if pain > 0:
                    cands.append(
                        {
                            "id": "body:pain",
                            "kind": "body",
                            "text": f"身体在报警：最近失败 {pain} 次",
                            "base": clamp(0.5 + pain * 0.08),
                            "why": "痛觉",
                        }
                    )
        except Exception:  # noqa: BLE001
            pass
        return cands

    def _refresh_workspace(self) -> Dict[str, Any]:
        if getattr(self, "workspace", None) is None:
            return {}
        try:
            result = self.workspace.compete(self._workspace_candidates())
            self._emit(
                "cognitive.workspace",
                {
                    "candidates": result.get("candidates"),
                    "winners": [item.get("kind") for item in (result.get("winners") or [])][:4],
                    "margin": result.get("margin"),
                },
            )
            return result
        except Exception as exc:  # noqa: BLE001
            log("workspace compete failed:", repr(exc))
            return {}

    def tool_predict(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """G1 事前：工具调用前先说出预期（由 tools/pre-execute 触发）。"""
        tool = str(params.get("tool") or "").strip()
        args = _tool_args_dict(params.get("args"))
        if not tool:
            return {"ok": False, "reason": "empty_tool"}
        capability = ""
        if getattr(self, "body", None) is not None:
            try:
                capability = self.body.capability_for_tool(tool)
            except Exception:  # noqa: BLE001
                capability = ""
        prior, why = self._capability_prior(capability)
        pre: Dict[str, Any] = {}
        if getattr(self, "ground_truth", None) is not None:
            try:
                pre = self.ground_truth.snapshot(tool, args)
            except Exception:  # noqa: BLE001
                pre = {}
        record: Dict[str, Any] = {}
        if getattr(self, "predictor", None) is not None:
            try:
                record = self.predictor.predict(tool, args, capability=capability, prior=prior, why=why)
            except Exception as exc:  # noqa: BLE001
                log("predict failed:", repr(exc))
        self._pre_by_tool[tool] = pre
        self._emit("learning.prediction", {"tool": tool, "capability": capability, "p": record.get("p")})
        return {"ok": True, "prediction": record, "capability": capability, "pre": pre}

    def tool_verify(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """G1 事后 + G2 真值：核验预测、算误差、回写校准/需求/身体。"""
        tool = str(params.get("tool") or "").strip()
        ok = bool(params.get("ok", True))
        output = params.get("output")
        args = _tool_args_dict(params.get("args"))
        capability = ""
        if getattr(self, "body", None) is not None:
            try:
                capability = self.body.capability_for_tool(tool)
            except Exception:  # noqa: BLE001
                capability = ""
        pre = self._pre_by_tool.pop(tool, {}) or {}
        verdict: Dict[str, Any] = {"score": None, "independent": False, "evidence": ["未接入真值层"]}
        if getattr(self, "ground_truth", None) is not None:
            try:
                verdict = self.ground_truth.adjudicate(tool, args, ok, output, pre, capability)
            except Exception as exc:  # noqa: BLE001
                log("ground truth failed:", repr(exc))
        independent = verdict.get("score")
        outcome = resolve_outcome(verdict, bool(ok))
        success = bool(outcome["success"])
        score = 0.85 if success else 0.3
        if outcome["independent"]:
            score = round(0.85 * float(independent) + 0.3 * (1.0 - float(independent)), 3)
        verification: Dict[str, Any] = {}
        if getattr(self, "predictor", None) is not None:
            try:
                verification = self.predictor.verify(
                    tool,
                    ok,
                    outcome_score=float(independent) if outcome["independent"] else None,
                    source=str(outcome["basis"]),
                )
            except Exception as exc:  # noqa: BLE001
                log("verify failed:", repr(exc))
        predicted = float(verification.get("predicted") or 0.6)
        domain = capability or tool or "conversation"
        try:
            self.self_model.record_experience(
                domain=domain,
                outcome_score=score,
                predicted_confidence=predicted,
                is_success=success,
            )
        except Exception as exc:  # noqa: BLE001
            log("self-model record (tool) failed:", repr(exc))
        gains: Dict[str, float] = {}
        try:
            gains = self.drive.apply_outcome(success, basis=str(outcome["basis"]))
        except Exception as exc:  # noqa: BLE001
            log("drive outcome (tool) failed:", repr(exc))
        if getattr(self, "body", None) is not None and capability:
            try:
                error_text = ""
                if not success:
                    error_text = "; ".join(str(x) for x in (verdict.get("evidence") or []))[:180]
                    error_text = error_text or str(output)[:120]
                self.body.record_action(capability, success=success, error=error_text)
            except Exception as exc:  # noqa: BLE001
                log("body record (tool) failed:", repr(exc))
        if getattr(self, "body_v2", None) is not None:
            try:
                token = self.body_v2.begin_action(
                    tool or capability or "tool", expected_success=predicted,
                    summary=str(args)[:120],
                )
                body_result = self.body_v2.finish_action(
                    token["action_id"], success=success,
                    error="" if success else str(output)[:160],
                    note=f"tool={tool}",
                )
                if not success:
                    self._frame(
                        "body.nociception",
                        f"工具 {tool or '未知'} 失败：伤害感受 "
                        f"{(body_result.get('nociception') or {}).get('intensity', 0)}",
                        source="body", salience=0.6,
                    )
                elif float(body_result.get("agency") or 0.0) < 0.5:
                    self._frame(
                        "body.error",
                        f"工具 {tool or '未知'} 结果与预期不符（能动感 {body_result.get('agency')}）",
                        source="body", salience=0.55,
                    )
            except Exception as exc:  # noqa: BLE001
                log("body v2 feedback failed:", repr(exc))
        self._ns_chain("action_feedback",
                       detail=f"{tool or 'tool'}:{'ok' if success else 'fail'}",
                       payload={"success": bool(success), "independent": bool(outcome.get("independent"))})
        if not success:
            self._ns_reflex("nociception_inhibit", detail=f"tool {tool or 'tool'} failed",
                            payload={"basis": outcome.get("basis")})
        if outcome.get("independent") and success and tool:
            # 只有独立核验通过的成功才沉淀为程序性技能，避免把工具自报当经验。
            try:
                skill_id = f"tool:{tool}"
                if skill_id in getattr(self.procedural, "skills", {}):
                    self.procedural.practice_skill(skill_id, True)
                else:
                    triggers = [tool]
                    if capability and capability != tool:
                        triggers.append(capability)
                    self.procedural.encode_skill(
                        skill_id, f"用 {tool} 完成任务", ["调用工具", "独立核验通过"],
                        context_triggers=triggers, domain=capability or tool,
                    )
                self._record_provenance(f"skill:{skill_id}", "tool_verified", ref="tool_verify")
                if getattr(self, "memory_field", None) is not None:
                    self.memory_field.encode(
                        "skill", f"技能「用 {tool} 完成任务」：调用工具 → 独立核验通过",
                        source="tool_verified", verified=True, confidence=0.9,
                        origin="tool_verify", needs={"competence": 0.8},
                    )
            except Exception as exc:  # noqa: BLE001
                log("procedural skill record failed:", repr(exc))
        if verdict.get("agreed") is False:
            try:
                self.self_view.attribute(f"工具 {tool} 的执行结果", did_i_cause=True, confidence=0.5)
            except Exception:  # noqa: BLE001
                pass
        self._emit(
            "learning.verification",
            {
                "tool": tool,
                "ok": bool(ok),
                "brier": verification.get("brier"),
                "independent": bool(verdict.get("independent")),
                "score": verdict.get("score"),
            },
        )
        self._refresh_workspace()
        self._refresh_loop()
        self._frame(
            "action.result",
            f"工具 {tool or '未知'}：{'成功' if success else '失败'}（{outcome.get('basis') or '—'}）",
            source="tool", salience=0.6 if success else 0.7,
            meta={"tool": tool, "capability": capability, "success": bool(success),
                  "independent": bool(outcome.get("independent")),
                  "basis": outcome.get("basis")},
        )
        self._save(force=True)
        return {
            "ok": True,
            "tool": tool,
            "capability": capability,
            "score": score,
            "outcome": outcome,
            "verdict": verdict,
            "prediction": verification,
            "need_gains": gains,
        }

    def _needs(self) -> Dict[str, float]:
        self.psi._sync()  # noqa: SLF001 - core 是唯一真相，读之前对齐
        with self.psi._lock:  # noqa: SLF001
            return dict(self.psi._state.needs_map)

    def _dominant(self) -> str:
        """主导需求按「剥夺程度」算，不是按数值大小。"""
        try:
            return str(self.psi.core.dominant())
        except Exception:  # noqa: BLE001
            needs = self._needs()
            return max(needs, key=needs.get) if needs else "growth"

    def _emotion(self) -> str:
        with self.psi._lock:  # noqa: SLF001
            return str(self.psi._state.emotion)

    def _attention(self) -> str:
        with self.psi._lock:  # noqa: SLF001
            return str(self.psi._state.attention_focus)

    def _arousal(self) -> float:
        with self.psi._lock:  # noqa: SLF001
            return float(self.psi._state.arousal)

    def _self_presence(self) -> float:
        with self.psi._lock:  # noqa: SLF001
            return float(self.psi._state.self_presence)

    def _refresh_continuity(self) -> None:
        payload = {
            "persona": self.persona,
            "turns": self.turns,
            "needs": self._needs(),
            "emotion": self._emotion(),
        }
        self.continuity = "sha256:" + hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()

    def _valence_from_text(self, text: str) -> float:
        positive = ("好", "谢", "喜欢", "开心", "棒", "厉害", "爱", "期待", "成功", "对")
        negative = ("坏", "糟", "讨厌", "难过", "生气", "失败", "错", "怕", "担心", "不行")
        score = sum(1 for w in positive if w in text) - sum(1 for w in negative if w in text)
        return clamp(0.08 * score, -1.0, 1.0)

    def _satisfy(self, need: str, amount: float, quality: float = 1.0) -> float:
        return self.psi.satisfy(need, amount, quality=quality)

    # ── ops ────────────────────────────────────────────────────────────
    def perceive(self, text: str, role: str = "user", intensity: float = 0.6) -> Dict[str, Any]:
        text = redact_sensitive(str(text or "")).strip()
        if not text:
            return self.state()
        self.tick(text)
        valence = self._valence_from_text(text)
        modality = "action" if role == "tool" else "perception"
        try:
            self.cs.experience(text[:800], modality=modality, intensity=clamp(intensity))
        except Exception as exc:  # noqa: BLE001
            log("conscious experience failed:", repr(exc))
        salience = abs(valence) + (0.3 if role == "user" else 0.1)
        if salience >= 0.28:
            Priority = self.eng["MemoryPriority"]
            priority = Priority.IMPORTANT if role == "user" else Priority.RELEVANT
            try:
                self.episodic.encode_episode(
                    f"{'用户说' if role == 'user' else '我做了'}：{text[:500]}",
                    emotional_valence=valence,
                    emotional_arousal=self._arousal(),
                    priority=priority,
                )
                self._record_provenance(
                    f"{'用户说' if role == 'user' else '我做了'}：{text[:500]}",
                    "user_said" if role == "user" else "self_inferred",
                    ref="episodic",
                )
            except Exception as exc:  # noqa: BLE001
                log("episode encode failed:", repr(exc))
        if role == "user":
            self.last_user_at = time.time()
            self.last_user_text = str(text or "")[:400]
            self._extract_owner_facts(text)
            self._vault_store(f"用户说：{text[:800]}", "conversation",
                              importance=0.45 + min(0.4, salience), source="user_said")
            self._field_observe(text, salience=salience, valence=valence)
            self._frame("perception.user", text[:200], source="user", salience=salience,
                        meta={"valence": round(valence, 3), "role": role})
        try:
            self.cs.update_narrative(f"{'用户' if role == 'user' else '行动'}：{text[:80]}", significance=clamp(salience))
        except Exception:  # noqa: BLE001
            pass
        self.narrative.append(f"{time.strftime('%H:%M')} {text[:120]}")
        self.narrative = self.narrative[-40:]
        if role == "user":
            self.turns += 1
            # 真实的满足：按投入程度给质量（长消息 > 短消息），再按效价修正
            quality = clamp(0.35 + min(1.0, len(text) / 240.0) * 0.5 + max(0.0, valence) * 0.3, 0.2, 1.4)
            self._satisfy("relatedness", 0.09, quality=quality)
            if valence < -0.25:
                self.psi.frustrate("certainty", 0.05)
            self.wm.add(f"用户在说：{text[:120]}", salience=0.55 + min(0.3, len(text) / 600.0), source="user")
            if self.usermodel:
                try:
                    self.usermodel.update_profile(text[:500])
                except Exception as exc:  # noqa: BLE001
                    log("usermodel update failed:", repr(exc))
            try:
                self.meta.begin(text)
                self.semantic_index.add(f"用户说：{text[:600]}", {"kind": "conversation"})
                hours_away = max(0.0, (time.time() - (self.bond.last_seen or time.time())) / 3600.0)
                self.bond.touch(text, hours_away)
            except Exception as exc:  # noqa: BLE001
                log("turn layers failed:", repr(exc))
        else:
            self._satisfy("certainty", 0.03, quality=0.5)
            if text:
                self.wm.add(str(text)[:120], salience=0.4, source="tool")
            self._frame("perception.tool", text[:200], source="tool", salience=salience)
            if getattr(self, "body", None) is not None and text:
                try:
                    cap = self._body_capability(str(text))
                    if cap:
                        ok = ("失败" not in text) and ("error" not in text.lower())
                        self.body.record_action(
                            cap,
                            success=ok,
                            error="" if ok else str(text)[:120],
                        )
                except Exception as exc:  # noqa: BLE001
                    log("body action record failed:", repr(exc))
        try:
            self.drive.tick()
        except Exception as exc:  # noqa: BLE001
            log("drive tick failed:", repr(exc))
        self._ns_chain("perceive_user" if role == "user" else "perceive_tool",
                       detail=text[:80], payload={"role": role})
        self._run_dynamics(text, role, valence, salience)
        self._emit(
            "perception.user" if role == "user" else "perception.tool",
            {"chars": len(text), "role": role, "intensity": round(float(intensity), 2)},
        )
        self._refresh_continuity()
        self._refresh_loop()
        self._save()
        # 身体图式：外感受（用户/工具信号）+ 内感受（需求）
        if getattr(self, "body", None) is not None:
            try:
                self.body.record_external("user.message" if role == "user" else "tool.result", text[:80])
            except Exception as exc:  # noqa: BLE001
                log("body external signal failed:", repr(exc))

        # P0/P1/P2：同一条感知让旁路内核独立跑一遍；需求语义同步进内核
        if getattr(self, "kernel_shadow", None) is not None:
            try:
                psi_snap = self.psi.snapshot()
                needs_now = dict(psi_snap.get("needs") or {})
                setpoints_now = dict(psi_snap.get("setpoints") or {})
                self.kernel_shadow.on_perceive(
                    text,
                    role=role,
                    turns=self.turns,
                    needs=needs_now,
                    setpoints=setpoints_now,
                )
                if role == "user":
                    self.kernel_shadow.sync_needs(needs_now, setpoints_now)
                if getattr(self, "body", None) is not None:
                    try:
                        self.body.sync_interoception(needs_now, setpoints=setpoints_now)
                    except Exception as exc:  # noqa: BLE001
                        log("body interoception failed:", repr(exc))
            except Exception as exc:  # noqa: BLE001
                log("kernel shadow perceive failed:", repr(exc))
        # P3：把这一轮对话沉淀进养成存储（人格从互动长出来，不写进 prompt）
        if getattr(self, "cultivation", None) is not None and role == "user":
            try:
                self.cultivation.record_turn(
                    self.turns,
                    text,
                    "",
                    mood=str(MOOD_WORDS.get(self.psi._state.emotion, self.psi._state.emotion)),  # noqa: SLF001
                    needs=dict(self.psi.snapshot().get("needs") or {}),
                )
            except Exception as exc:  # noqa: BLE001
                log("cultivation record failed:", repr(exc))
        return self.state()

    @staticmethod
    def _keywords(query: str) -> List[str]:
        """Word tokens plus Chinese character bigrams (the engine tokenizer splits on spaces)."""
        cleaned = query
        for mark in ("，", "。", "？", "！", "、", "?", "!", ".", ",", "：", ":", "\n", "\t"):
            cleaned = cleaned.replace(mark, " ")
        words = [w for w in cleaned.split() if w]
        grams: List[str] = []
        for word in words:
            if len(word) >= 2:
                grams.extend(word[i : i + 2] for i in range(len(word) - 1))
        seen = []
        for item in words + grams:
            if item not in seen:
                seen.append(item)
        return seen[:10]

    def _search_episodes(self, query: str, limit: int):
        """混合检索：关键词重叠 + 新鲜度 + 情绪显著度 + 记忆强度。"""
        try:
            return self.mem_ext.recall(query, limit=max(1, limit))
        except Exception as exc:  # noqa: BLE001
            log("hybrid episode search failed:", repr(exc))
            return []

    def recall(self, query: str, limit: int = 5) -> Dict[str, Any]:
        query = str(query or "").strip()
        limit = max(1, min(12, int(limit or 5)))
        groups: List[Tuple[str, List[Dict[str, Any]]]] = []
        field_items: List[Dict[str, Any]] = []
        field_confidence: Optional[float] = None
        field_uncertain: Optional[bool] = None
        if query:
            field_obj = getattr(self, "memory_field", None)
            if field_obj is not None:
                try:
                    field_out = field_obj.activate(query, need_weights=self._need_deficits(),
                                                   limit=limit + 3)
                    field_items = field_out.get("results") or []
                    field_confidence = field_out.get("confidence")
                    field_uncertain = field_out.get("uncertain")
                    active_ids = field_out.get("active_ids") or []
                    if active_ids:
                        # Recall is reconsolidation: strengthen and Hebbian-link what surfaced.
                        field_obj.reinforce(active_ids, query)
                except Exception as exc:  # noqa: BLE001
                    log("memory field recall failed:", repr(exc))
            try:
                items: List[Dict[str, Any]] = []
                for score, trace in self._search_episodes(query, limit):
                    content = str(trace.content)
                    items.append(
                        {
                            "kind": "episodic",
                            "text": content,
                            "score": round(score, 3),
                            "at": time.strftime("%m-%d %H:%M", time.localtime(trace.timestamp)),
                            "ts": float(getattr(trace, "timestamp", 0.0) or 0.0),
                            "source": "user_said" if content.startswith("用户说：") else "",
                        }
                    )
                groups.append(("episodic", items))
            except Exception as exc:  # noqa: BLE001
                log("episodic recall failed:", repr(exc))
            try:
                items = []
                for concept_id, score in self.semantic.query(self._keywords(query), max_results=limit):
                    concept = self.semantic.concepts.get(concept_id, {})
                    text = f"{concept_id}：{(concept or {}).get('definition', '')}"
                    items.append({"kind": "semantic", "text": text[:300],
                                  "score": round(float(score), 3), "at": ""})
                groups.append(("semantic", items))
            except Exception as exc:  # noqa: BLE001
                log("semantic recall failed:", repr(exc))
            try:
                items = []
                for skill in self.procedural.retrieve_skill(query, max_results=2):
                    items.append(
                        {
                            "kind": "procedural",
                            "text": f"技能「{skill.get('name')}」：{' → '.join(skill.get('steps') or [])}",
                            "score": round(float(skill.get("proficiency") or 0.0), 3),
                            "at": "",
                        }
                    )
                groups.append(("procedural", items))
            except Exception as exc:  # noqa: BLE001
                log("procedural recall failed:", repr(exc))
            try:
                groups.append(("vault", self._vault_search(query, limit)))
            except Exception as exc:  # noqa: BLE001
                log("vault recall failed:", repr(exc))
            try:
                items = [{**item, "at": ""} for item in self.semantic_index.recall(query, top_k=5)]
                groups.append(("semantic-index", items))
            except Exception as exc:  # noqa: BLE001
                log("semantic index recall failed:", repr(exc))
            if field_items:
                groups.insert(0, ("field", field_items))
        results = merge_recall(groups, query=query, limit=limit + 3)
        try:
            results = rerank_results(results, query)
        except Exception as exc:  # noqa: BLE001
            log("recall rerank failed:", repr(exc))
        self._ns_chain("recall", detail=query[:80])
        return {
            "query": query, "results": results[: limit + 3],
            "memory_confidence": field_confidence,
            "uncertain": field_uncertain,
            "reconstructed": bool(field_items),
            "state": self.state(),
        }

    def remember(
        self,
        text: str,
        kind: str = "episode",
        subject: str = "",
        predicate: str = "",
        obj: str = "",
        steps: Optional[List[str]] = None,
        source: str = "self_inferred",
    ) -> Dict[str, Any]:
        text = redact_sensitive(str(text or "")).strip()
        subject = redact_sensitive(subject)
        obj = redact_sensitive(obj)
        if not text and not (subject and obj):
            return {"ok": False, "receipt": "没有可记的内容", "state": self.state()}
        kind = str(kind or "episode").lower()
        receipt = ""
        if kind == "fact" or (subject and obj):
            try:
                subject_s = str(subject or "用户")[:120]
                predicate_s = str(predicate or "related_to")[:120]
                object_s = str(obj or text)[:240]
                if contains_junk_marker(subject_s) or contains_junk_marker(object_s):
                    return {"ok": False, "receipt": "拒绝写入：内容像自动生成的垃圾概念",
                            "state": self.state()}
                self.semantic.encode_fact(subject_s, predicate_s, object_s, confidence=0.85)
                try:
                    if getattr(self, "beliefs", None) is not None:
                        self.beliefs.assert_fact(subject_s, predicate_s, object_s,
                                                 source=source, confidence=0.85, note="remember")
                except Exception as exc:  # noqa: BLE001
                    log("belief assert failed:", repr(exc))
                try:
                    self.episodic.encode_episode(
                        f"事实：{subject_s} {predicate_s} {object_s}",
                        emotional_valence=0.15,
                        emotional_arousal=0.3,
                        priority=self.eng["MemoryPriority"].IMPORTANT,
                    )
                except Exception as exc:  # noqa: BLE001
                    log("fact mirror failed:", repr(exc))
                try:
                    self.world.note_fact(subject_s, predicate_s, object_s)
                    self.semantic_index.add(f"事实：{subject_s} {predicate_s} {object_s}", {"kind": "fact"})
                except Exception as exc:  # noqa: BLE001
                    log("world note failed:", repr(exc))
                receipt = f"记下一个事实：{subject_s} {predicate_s} {object_s}"
            except Exception as exc:  # noqa: BLE001
                log("fact encode failed:", repr(exc))
        elif kind == "skill":
            try:
                self.procedural.encode_skill(
                    f"skill-{int(time.time())}",
                    text[:120],
                    [str(s)[:200] for s in (steps or [])][:12],
                    domain="conversation",
                )
                receipt = f"学到一个技能：{text[:60]}"
            except Exception as exc:  # noqa: BLE001
                log("skill encode failed:", repr(exc))
        if not receipt:
            try:
                self.episodic.encode_episode(
                    text[:500],
                    emotional_valence=self._valence_from_text(text),
                    emotional_arousal=self._arousal(),
                    priority=self.eng["MemoryPriority"].IMPORTANT,
                )
                receipt = f"记住了：{text[:60]}"
            except Exception as exc:  # noqa: BLE001
                log("episode encode failed:", repr(exc))
                receipt = "记忆写入失败"
        try:
            if kind == "fact":
                self._vault_store(f"事实：{subject} {predicate} {obj}".strip(), "semantic",
                                  importance=0.85, source=source)
            elif kind == "skill":
                self._vault_store(f"技能：{text}：{' → '.join(steps or [])}", "procedural",
                                  importance=0.8, source=source)
            else:
                self._vault_store(text, "episode", importance=0.7, source=source)
        except Exception as exc:  # noqa: BLE001
            log("vault remember failed:", repr(exc))
        growth_gain = 0.0
        if kind in ("fact", "skill"):
            # 只有写入新事实/技能这种真实学习事件才满足 growth
            growth_gain = self._satisfy("growth", 0.05, quality=0.85)
        self._record_provenance(text or f"{subject} {predicate} {obj}", source,
                                ref=f"remember:{kind}")
        self._ns_chain("remember", detail=(text or subject)[:80])
        self._save()
        return {
            "ok": True,
            "receipt": receipt,
            "need_gains": {"growth": round(growth_gain, 4)} if growth_gain else {},
            "state": self.state(),
        }

    def reflect(self, output: str = "", success: bool = True, connection: bool = False) -> Dict[str, Any]:
        output = str(output or "")
        self.tick()
        score = 0.85 if success else 0.3
        try:
            self.self_model.record_experience(
                domain="conversation",
                outcome_score=score,
                predicted_confidence=0.6,
                is_success=success,
            )
        except Exception as exc:  # noqa: BLE001
            log("self-model record failed:", repr(exc))
        try:
            self.cs.experience(
                f"行动完成：{output[:200]}" if output else "一轮对话结束",
                modality="action",
                intensity=0.55 if success else 0.7,
            )
        except Exception:  # noqa: BLE001
            pass
        # 需求回写交给 drive.apply_outcome（唯一的反馈弧）；reflect 的成功是自报，
        # 因此按 self_report 降权，不再额外满足 competence。
        if connection:
            self._satisfy("relatedness", 0.1, quality=1.0)
        try:
            self.cs.update_narrative("我完成了一轮交流" if success else "这一轮不太顺利", significance=0.6)
        except Exception:  # noqa: BLE001
            pass
        # ── 反馈弧：行动结果回写需求 / 归因 / 工作记忆 / 记忆巩固 ──
        outcome_gains: Dict[str, float] = {}
        try:
            outcome_gains = self.drive.apply_outcome(success, basis="self_report")
        except Exception as exc:  # noqa: BLE001
            log("drive outcome failed:", repr(exc))
        try:
            self.self_view.attribute(output or "这一轮的行动", did_i_cause=success, confidence=0.7)
        except Exception as exc:  # noqa: BLE001
            log("attribution failed:", repr(exc))
        self._remember_turn_summary(output, success)
        # 自传体：把「做过什么」写成一条会留下来的关键事件（不是最近 N 条消息）
        try:
            Event = self.eng["AutobiographicalEvent"]
            event = Event(
                event_type="milestone" if success else "failure",
                description=str(output or "完成了一轮交流")[:200],
                domain="conversation",
                significance=0.7 if success else 0.6,
                emotional_impact=float(self.psi.snapshot().get("valence") or 0.0),
                lessons=[],
                changed_self_view=bool(output),
            )
            self.self_model.autobiography.append(event)
            self.self_model._update_key_events(event)
            self.self_view.story()  # 刷新「我的故事」摘要
        except Exception as exc:  # noqa: BLE001
            log("autobiography failed:", repr(exc))
        except Exception as exc:  # noqa: BLE001
            log("attribution failed:", repr(exc))
        try:
            if output:
                self.wm.add(f"我刚做完：{output[:120]}", salience=0.6, source="self")
            if self.turns % 20 == 0:
                self.mem_ext.consolidate()
        except Exception as exc:  # noqa: BLE001
            log("post-reflect maintenance failed:", repr(exc))
        meta_result: Dict[str, Any] = {}
        try:
            predicted = float(self.self_view.calibration().get("self_efficacy") or 0.6)
            meta_result = self.meta.finish(
                output or "这一轮的行动", "success" if success else "failure", confidence=predicted
            )
        except Exception as exc:  # noqa: BLE001
            log("meta finish failed:", repr(exc))
        try:
            if self.turns % 10 == 0:
                self.world.save()
        except Exception as exc:  # noqa: BLE001
            log("world save failed:", repr(exc))
        reflection = ""
        try:
            reflection = str(self.self_model.reflection("brief"))
        except Exception:  # noqa: BLE001
            pass
        self._refresh_continuity()
        self._save(force=True)
        # 身体图式：一轮表达也是身体动作（本体感数据来源）
        if getattr(self, "body", None) is not None:
            try:
                self.body.record_action("conversation.reply", success=bool(success))
            except Exception as exc:  # noqa: BLE001
                log("body reply record failed:", repr(exc))
        # P3：定期把重复出现的话题巩固成语义事实（只在真重复时才记）
        if getattr(self, "cultivation", None) is not None:
            try:
                consolidated = self.cultivation.consolidate()
                if int(consolidated.get("new_facts") or 0) > 0:
                    self._satisfy("growth", 0.04, quality=0.8)
            except Exception as exc:  # noqa: BLE001
                log("cultivation consolidate failed:", repr(exc))
        # P2：这一轮的行动结果喂回内核（psi 更新 / 世界模型 / 自我模型校准）
        if getattr(self, "kernel_shadow", None) is not None:
            try:
                self.kernel_shadow.on_observe({"success": bool(success), "capability": "conversation"})
            except Exception as exc:  # noqa: BLE001
                log("kernel observe failed:", repr(exc))
        self._emit("agency.outcome", {"success": bool(success), "connection": bool(connection)})
        self._refresh_loop()
        self._frame("reflection", output or ("这一轮顺利" if success else "这一轮不顺利"),
                    source="self", salience=0.55 if success else 0.65,
                    meta={"success": bool(success), "connection": bool(connection)})
        self._ns_chain("reflect", detail=(output or "")[:80],
                       payload={"success": bool(success)})
        self._refresh_narrative()
        self._refresh_persona()
        self._agency_tick()
        self._refresh_diary()
        return {
            "ok": True,
            "reflection": reflection,
            "need_gains": outcome_gains,
            "self": self.self_view.headline(),
            "biases": meta_result.get("biases") or [],
            "bias_line": self.meta.bias_line(),
            "style": self.style.style(self.psi.snapshot()),
            "state": self.state(),
        }

    # ── 驱动 / 自我 / 记忆维护 ─────────────────────────────────────────
    def intent(self, force: bool = False) -> Dict[str, Any]:
        """看一眼「我现在想干什么」。force=True 时忽略全局间隔，直接竞争一次。"""
        winner = None
        try:
            self.psi._update_needs(None)  # noqa: SLF001
            self.psi._select_attention()  # noqa: SLF001
            if force:
                self.drive._last_surface_at = 0.0  # noqa: SLF001 - 手动催促一次
                for drive in self.drive.last_surfaced:
                    self.drive.last_surfaced[drive] = 0.0
            winner = self.drive.tick()
        except Exception as exc:  # noqa: BLE001
            log("intent failed:", repr(exc))
        pending = self._mirror_intention(winner.to_dict() if winner else (self.drive.pending or None))
        purpose_cands = []
        try:
            purpose_cands = self.purpose.candidates()
            if not pending and purpose_cands:
                top = purpose_cands[0]
                pending = {
                    "id": f"purpose:{top['channel']}",
                    "drive": top["channel"],
                    "action": top["label"],
                    "urgency": round(float(top["drive"]), 3),
                    "why": top["why"],
                    "kind": "purpose",
                    "surfaced_at": time.time(),
                }
        except Exception as exc:  # noqa: BLE001
            log("purpose candidates failed:", repr(exc))
        return {
            "ok": True,
            "intention": pending,
            "purpose_candidates": purpose_cands,
            "open_commitments": self.drive.open_commitments(),
            "drive": self.drive.status(),
            "purpose": self.purpose.status(),
            "state": self.state(),
        }

    def initiative(self, spoken: bool = False) -> Dict[str, Any]:
        """主动开口的决策点。

        只在「真有意图 + 不在冷却期」时建议开口；说不说、怎么说，交给表达层。
        spoken=True 表示这次真的说出口了，意图消费掉。
        """
        now = time.time()
        intention: Optional[Dict[str, Any]] = None
        pending = self.drive.pending
        if pending and now - float(pending.get("surfaced_at") or 0) < 12 * 3600:
            intention = pending
        else:
            try:
                winner = self.drive.tick()
            except Exception as exc:  # noqa: BLE001
                log("initiative drive tick failed:", repr(exc))
                winner = None
            if winner:
                intention = winner.to_dict()
        intention = self._mirror_intention(intention)
        should = bool(intention) and float(intention.get("urgency") or 0) >= 0.55
        if should and spoken:
            self._close_kernel_intention(note="说出口了")
            self.drive.pending = None
            self._save(force=True)
        return {
            "ok": True,
            "should_speak": should,
            "intention": intention if should else None,
            "spoken": bool(should and spoken),
            "hint": "时机合适、不是打扰的话，可以用第一人称提一句；不合适就别说，硬说会变成播报。",
            "state": self.state(),
        }

    def decide(self, action: str) -> Dict[str, Any]:
        """行动前的价值仲裁：allow / verify_first / confirm / refuse。"""
        result = self.self_view.decide(action)
        try:
            last_cycle = None
            if getattr(self, "dynamics", None) is not None:
                last_cycle = self.dynamics.last_cycle
            gated = metacognitive_gate(result, last_cycle)
            if gated.get("metacognitive", {}).get("downgraded"):
                self._frame(
                    "metacognition.gate",
                    f"元认知门：{str(action)[:80]} allow→verify_first（"
                    + "；".join(gated["metacognitive"].get("reasons") or []) + "）",
                    source="self", salience=0.55,
                    meta={"action": str(action)[:120],
                          "reasons": gated["metacognitive"].get("reasons")},
                )
            result = gated
        except Exception as exc:  # noqa: BLE001
            log("metacognitive gate failed:", repr(exc))
        self._save(force=True)
        return {"ok": True, **result, "state": self.state()}

    def competence_gate(self, action: str) -> Dict[str, Any]:
        """只问「我会不会、我准不准」，不做价值仲裁。"""
        return {"ok": True, **self.self_view.competence_gate(action)}

    def _self_assess_view(self) -> List[Dict[str, Any]]:
        """把 self_assess 从账本变成可读的自评：哪些域稳、哪些域弱、数据够不够。"""
        out: List[Dict[str, Any]] = []
        seen = set()
        try:
            skills = self.self_view.skills()
        except Exception:  # noqa: BLE001
            skills = []
        for skill in skills[:4]:
            domain = str(skill.get("domain") or "")
            if not domain or domain in seen:
                continue
            seen.add(domain)
            try:
                out.append(self.self_view.assess_action(domain))
            except Exception:  # noqa: BLE001
                continue
        return out

    def world_query(self, query: str) -> Dict[str, Any]:
        return {"ok": True, "world": self.world.summary(), **self.world.query(query)}

    def world_predict(self, entity: str, horizon: float = 1.0) -> Dict[str, Any]:
        return {"ok": True, **self.world.predict(entity, horizon=horizon)}

    def meta_report(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "report": self.meta.report(),
            "bias_line": self.meta.bias_line(),
            "introspection": self.meta.introspection(),
        }

    def bond_summary(self, hours_away: Optional[float] = None) -> Dict[str, Any]:
        summary = self.bond.summary()
        miss = self.bond.miss_message(hours_away)
        self._save(force=True)
        return {"ok": True, "summary": summary, "miss": miss, "state": self.state()}

    def advance(self, hours: float = 1.0) -> Dict[str, Any]:
        """把内在时间往前推（模拟离线时间，也给测试用）。不会把时间戳推到未来。"""
        hours = max(0.0, float(hours))
        now = time.time()
        self.psi.core.last_update = now - hours * 3600.0
        self.psi.core.advance(now)
        self.psi._sync()  # noqa: SLF001
        self._save(force=True)
        return {"ok": True, "advanced_hours": hours, "state": self.state()}

    def commit(self, drive: str = "", summary: str = "",
               intention: Optional[Dict[str, Any]] = None, due: float = 0.0) -> Dict[str, Any]:
        intention = intention or self.drive.pending or {}
        if drive and not intention:
            intention = {"drive": drive, "need": drive, "why": "", "action": ""}
        if not intention:
            return {"ok": False, "receipt": "此刻没有想做的事，不用硬承诺", "state": self.state()}
        result = self.drive.commit(intention, summary=summary, due=due)
        self._frame("intention.commit", f"接下意图：{summary or intention.get('action') or drive}",
                    source="self", salience=0.6,
                    meta={"drive": intention.get("drive"), "due": float(due or 0.0)})
        self._ns_chain("commit", detail=(summary or drive or "intention")[:80])
        try:
            if getattr(self, "relationship_kernel", None) is not None:
                commitment = result.get("commitment") or {}
                text = summary or commitment.get("summary") or "承诺"
                self.relationship_kernel.add_event(
                    "promise", f"约定：{text}", source="self",
                    meta={"commitment_id": commitment.get("id"),
                          "drive": intention.get("drive"), "due": float(due or 0.0)},
                )
        except Exception as exc:  # noqa: BLE001
            log("relationship promise event failed:", repr(exc))
        self._save(force=True)
        commitment = result.get("commitment") or {}
        if getattr(self, "kernel_shadow", None) is not None and commitment.get("id"):
            try:
                self.kernel_shadow.on_commit(
                    str(commitment.get("id")),
                    summary=str(commitment.get("summary") or summary or ""),
                    drive=str(commitment.get("drive") or ""),
                )
            except Exception as exc:  # noqa: BLE001
                log("kernel shadow commit failed:", repr(exc))
        return {"ok": True, "receipt": "记下了这个承诺", **result, "state": self.state()}

    def close_commitment(self, commitment_id: str, outcome: str = "done", note: str = "") -> Dict[str, Any]:
        agency_goal = None
        evidence = None
        close_quality = 0.8
        try:
            if getattr(self, "agency", None) is not None:
                agency_goal = self.agency.find_by_commitment(commitment_id)
                if agency_goal is not None:
                    evidence = self._agency_evidence(agency_goal, outcome)
                    if outcome == "done":
                        close_quality = {"independent": 0.9, "user_confirmed": 0.65}.get(
                            str(evidence.get("level")), 0.3)
                    else:
                        close_quality = 0.3
        except Exception as exc:  # noqa: BLE001
            log("agency evidence check failed:", repr(exc))
        result = self.drive.close(commitment_id, outcome=outcome, note=note,
                                  quality=close_quality)
        if result.get("ok") and not result.get("already_closed"):
            self._frame("intention.close", f"承诺{outcome}：{note or commitment_id}",
                        source="self", salience=0.6,
                        meta={"commitment_id": commitment_id, "outcome": outcome,
                              "verification": evidence})
            try:
                if getattr(self, "agency", None) is not None:
                    goal = self.agency.on_commitment_closed(
                        commitment_id, outcome=outcome, note=note, evidence=evidence)
                    if goal:
                        self._frame("intention.close",
                                    f"自主目标{goal.get('status')}：{goal.get('title')}（"
                                    f"{(goal.get('verification') or {}).get('level', '—')}）",
                                    source="self", salience=0.6,
                                    meta={"agency_goal": goal.get("id")})
            except Exception as exc:  # noqa: BLE001
                log("agency close linkage failed:", repr(exc))
            try:
                if getattr(self, "relationship_kernel", None) is not None:
                    kind = {"done": "promise_kept", "abandoned": "promise_dropped"}.get(
                        str(outcome), "promise_closed")
                    self.relationship_kernel.add_event(
                        kind, f"承诺{outcome}：{note or commitment_id}", source="self",
                        meta={"commitment_id": commitment_id, "outcome": outcome},
                    )
            except Exception as exc:  # noqa: BLE001
                log("relationship promise close event failed:", repr(exc))
        self._save(force=True)
        if getattr(self, "kernel_shadow", None) is not None and result.get("ok") and not result.get("already_closed"):
            try:
                self.kernel_shadow.on_close(commitment_id, outcome=outcome, note=note)
            except Exception as exc:  # noqa: BLE001
                log("kernel shadow close failed:", repr(exc))
        return {**result, "state": self.state()}

    def assess(self, domain: str) -> Dict[str, Any]:
        return {"ok": True, "assess": self.self_view.assess(domain), "state": self.state()}

    def attribute(self, event: str, did_i_cause: bool = True, confidence: float = 0.7) -> Dict[str, Any]:
        entry = self.self_view.attribute(event, did_i_cause, confidence)
        self._save(force=True)
        return {"ok": True, "attribution": entry, "state": self.state()}

    def check_value(self, action: str) -> Dict[str, Any]:
        return {"ok": True, **self.self_view.check_action(action)}

    def consolidate(self) -> Dict[str, Any]:
        self._emit("memory.consolidate", {})
        result = self.mem_ext.consolidate()
        self._save(force=True)
        return {**result, "state": self.state()}

    def forget(self) -> Dict[str, Any]:
        self._emit("memory.forget", {})
        result = self.mem_ext.forget()
        self._save(force=True)
        return {**result, "state": self.state()}

    def boot(self, name: str = "", origin: str = "", anchor: str = "") -> Dict[str, Any]:
        if name:
            self.persona["name"] = name
            self.cs.agent_name = name
            self.self_model.agent_name = name
        if origin:
            self.persona["origin"] = origin
        if anchor:
            self.persona["anchor"] = anchor
        self.persona["born_at"] = self.persona.get("born_at") or time.strftime("%Y-%m")
        self._refresh_continuity()
        self._save(force=True)
        return {"ok": True, "persona": dict(self.persona), "state": self.state()}

    # ── snapshot ───────────────────────────────────────────────────────
    def _skills_summary(self) -> List[str]:
        out = []
        for domain, profile in sorted(self.self_model.skills.items(), key=lambda kv: -kv[1].attempts)[:5]:
            try:
                out.append(f"{domain}({profile.proficiency.value},{profile.success_rate:.0%})")
            except Exception:  # noqa: BLE001
                out.append(str(domain))
        return out

    def vault_op(self, params: Dict[str, Any]) -> Dict[str, Any]:
        action = str(params.get("action") or "stats")
        limit = max(1, min(20, int(params.get("limit") or 5)))
        if action == "search":
            return {
                "ok": True,
                "action": "search",
                "results": self._vault_search(str(params.get("query") or ""), limit),
                "vault": self._vault_stats(),
            }
        if action in ("recent", "important"):
            items: List[Dict[str, Any]] = []
            if self.vault:
                try:
                    for entry in self.vault.get_important(limit=limit):
                        mtype = getattr(entry.type, "value", str(entry.type))
                        items.append(
                            {
                                "kind": f"vault:{mtype}",
                                "text": str(entry.content)[:400],
                                "score": round(clamp(float(entry.importance or 0.5)), 3),
                                "at": time.strftime("%m-%d %H:%M", time.localtime(entry.created_at or time.time())),
                            }
                        )
                except Exception as exc:  # noqa: BLE001
                    log("vault recent failed:", repr(exc))
            return {"ok": True, "action": action, "results": items, "vault": self._vault_stats()}
        return {"ok": True, "action": "stats", "vault": self._vault_stats()}

    def state(self) -> Dict[str, Any]:
        self.psi._sync()  # noqa: SLF001
        needs = self._needs()
        dominant = self._dominant()
        emotion = self._emotion()
        frames = []
        try:
            for frame in list(getattr(self.cs, "frames", []))[-6:]:
                summary = getattr(frame, "to_summary", None)
                if callable(summary):
                    frames.append(str(summary())[:200])
                else:
                    frames.append(str(getattr(frame, "content", ""))[:200])
        except Exception:  # noqa: BLE001
            pass
        try:
            recent = [t.content[:160] for t in list(self.episodic.episodes)[-3:]]
        except Exception:  # noqa: BLE001
            recent = []
        narrative = ""
        try:
            narrative = str(self.cs.narrative_thread)[:400]
        except Exception:  # noqa: BLE001
            pass
        sm_stats: Dict[str, Any] = {}
        try:
            sm_stats = {
                "actions": self.self_model.total_actions,
                "success_rate": round(
                    self.self_model.total_successes / max(1, self.self_model.total_actions), 3
                ),
                "self_efficacy": round(self.self_model.current_self_efficacy, 3),
                "stability": round(self.self_model.self_concept_stability, 3),
                "skills": self._skills_summary(),
            }
        except Exception:  # noqa: BLE001
            pass
        return {
            "ok": True,
            "name": self.persona.get("name"),
            "archetype": self.persona.get("archetype"),
            "origin": self.persona.get("origin"),
            "born_at": self.persona.get("born_at"),
            "anchor": self.persona.get("anchor"),
            "self_model": self.persona.get("self_model"),
            "turns": self.turns,
            "continuity": self.continuity,
            "cycle": int(self.psi._state.cycle),  # noqa: SLF001
            "needs": {k: round(v, 3) for k, v in needs.items()},
            "dominant": dominant,
            "emotion": emotion,
            "mood": MOOD_WORDS.get(emotion, emotion),
            "attention": self._attention(),
            "arousal": round(self._arousal(), 3),
            "self_presence": round(self._self_presence(), 3),
            "prediction_error": round(float(self.psi._state.prediction_error), 3),  # noqa: SLF001
            "narrative": narrative,
            "frames": frames,
            "recent_memories": recent,
            "memory": {
                "episodic": len(self.episodic.episodes),
                "semantic": len(self.semantic.concepts),
                "procedural": len(self.procedural.skills),
                "vault": self._vault_stats(),
            },
            "self": sm_stats,
            "core": self.psi.snapshot(),
            "drive": self.drive.status(),
            "purpose": self.purpose.status(),
            "self_view": {
                "headline": self.self_view.headline(),
                "values": self.self_view.values_summary(),
                "boundaries": self.self_view.boundaries(),
                "calibration": self.self_view.calibration(),
                "story": self.self_view.story_digest,
                "strengths": self.self_view.strengths(),
                "weaknesses": self.self_view.weaknesses(),
            },
            "working_memory": self.wm.to_list(),
            "identity": {
                "available": bool(self.identity.get("available")),
                "anchor": format_anchor(self.identity),
                "self": self.identity.get("self") or {},
                "origin": self.identity.get("origin") or {},
                "other_agents": self.identity.get("other_agents") or [],
                "fingerprint": self.identity.get("anchor_fingerprint"),
            },
            "user": self.user_profile(),
            "meta": {
                "bias_line": self.meta.bias_line(),
                "recent_biases": self.meta.recent_biases[-5:],
                "report": self.meta.last_report,
            },
            "world": self.world.summary(),
            "bond": {
                "available": self.bond.available(),
                "summary": self.bond.summary(),
                "miss": self.bond.last_miss,
            },
            "style": self.style.style(self.psi.snapshot()),
            "maintenance": self.mem_ext.stats(),
            "predict": self.predictor.stats_view() if getattr(self, "predictor", None) is not None else {},
            "ground_truth": self.ground_truth.stats_view() if getattr(self, "ground_truth", None) is not None else {},
            "workspace": self.workspace.summary() if getattr(self, "workspace", None) is not None else {},
            "self_assess": self._self_assess_view(),
            "commitments": self.drive.open_commitments(),
            "memory_maintenance": self.mem_ext.stats(),
            "offline": self._offline_report,
            "lifeline": getattr(self, "_lifeline", {}),
            "cultivation": self.cultivation.summary() if getattr(self, "cultivation", None) is not None else {},
            "body": self.body.summary() if getattr(self, "body", None) is not None else {},
            "body_v2": (self.body_v2.summary()
                        if getattr(self, "body_v2", None) is not None else {}),
            "nervous_system": (self.nervous_system.summary()
                               if getattr(self, "nervous_system", None) is not None else {}),
            "dynamics": (self.dynamics.summary()
                         if getattr(self, "dynamics", None) is not None else {}),
            "narrative_engine": (self.narrative_engine.summary()
                                 if getattr(self, "narrative_engine", None) is not None else {}),
            "beliefs": (self.beliefs.summary()
                        if getattr(self, "beliefs", None) is not None else {}),
            "agency": (self.agency.summary()
                       if getattr(self, "agency", None) is not None else {}),
            "persona_engine": (self.persona_engine.summary()
                               if getattr(self, "persona_engine", None) is not None else {}),
            "temporal": self._temporal_view(),
            "diary": (self.diary.summary()
                      if getattr(self, "diary", None) is not None else {}),
            "kernel": self._kernel_view(),
            "kernels": self.kernels.snapshot() if getattr(self, "kernels", None) is not None else {},
            "bus": self.bus.summary() if getattr(self, "bus", None) is not None else {},
            "contract": self._contract_summary(),
            "memory_field": (self.memory_field.stats()
                             if getattr(self, "memory_field", None) is not None else {}),
            "stream": (self.stream.summary()
                       if getattr(self, "stream", None) is not None else {}),
            "boot": dict(getattr(self, "boot_packet", {}) or {}),
            "relationship": {
                "since": round(float(getattr(self, "relationship_since", 0.0) or 0.0), 3),
                "days": days_since(float(getattr(self, "relationship_since", 0.0) or 0.0)),
            },
            "identity_kernel": (self.identity_kernel.summary()
                                if getattr(self, "identity_kernel", None) is not None else {}),
            "voice": (self.voice.summary()
                      if getattr(self, "voice", None) is not None else {}),
            "relationship_kernel": (self.relationship_kernel.summary()
                                    if getattr(self, "relationship_kernel", None) is not None else {}),
            "as_of": now_iso(),
        }


# ────────────────────────────────────────────────────────────────────────────
# JSONL protocol
# ────────────────────────────────────────────────────────────────────────────

def build_lifeform(args: argparse.Namespace) -> LaapLifeform:
    overrides = {}
    for key in ("name", "archetype", "origin", "anchor", "self_model"):
        value = getattr(args, key, "")
        if value:
            overrides[key] = value
    client_root = Path(args.client_root).resolve() if getattr(args, "client_root", "") else None
    return LaapLifeform(
        Path(args.root).resolve(),
        Path(args.state_dir).resolve(),
        overrides,
        client_root=client_root,
        vault_path=str(getattr(args, "vault_path", "") or ""),
        vault_passphrase=str(getattr(args, "vault_passphrase", "") or ""),
        identity_agent=str(getattr(args, "identity_agent", "") or ""),
        model_id=str(getattr(args, "model_id", "") or ""),
        session_id=str(getattr(args, "session_id", "") or ""),
    )


def dispatch(life: LaapLifeform, op: str, params: Dict[str, Any]) -> Any:
    if op in ("ping", "health"):
        return {"ok": True, "pong": True, "pid": os.getpid(), "as_of": now_iso()}
    if op == "state":
        return life.state()
    if op == "contract":
        return life.contract()
    if op == "provenance":
        return {"ok": True, "provenance": life.provenance_summary()}
    if op == "stream":
        journal = getattr(life, "stream", None)
        if journal is None:
            return {"ok": False, "error": "stream unavailable"}
        limit = int(params.get("limit") or 10)
        kinds = params.get("kinds") if isinstance(params.get("kinds"), list) else None
        return {"ok": True, "frames": journal.recent(limit=limit, kinds=kinds),
                "summary": journal.summary(), "verify": journal.verify_chain(),
                "boot": dict(getattr(life, "boot_packet", {}) or {})}
    if op == "self_kernel":
        action = str(params.get("action") or "summary")
        kernel = getattr(life, "identity_kernel", None)
        voice = getattr(life, "voice", None)
        relation = getattr(life, "relationship_kernel", None)
        if action == "update_voice" and kernel is not None:
            patch = params.get("voice") if isinstance(params.get("voice"), dict) else {}
            kernel.update_voice(patch)
            life._ns_chain("self_modify", detail="update_voice")  # noqa: SLF001
        elif action == "voice_exemplar" and voice is not None:
            voice.add(str(params.get("text") or ""), context=str(params.get("context") or ""))
        elif action == "check_style":
            spec = (kernel.contract.get("voice") if kernel is not None else None)
            return {"ok": True, "style_check": check_style(str(params.get("text") or ""), spec)}
        elif action == "relationship_event" and relation is not None:
            relation.add_event(str(params.get("kind") or "note"),
                               str(params.get("text") or ""),
                               source=str(params.get("source") or "user_said"))
        return {
            "ok": True,
            "identity_kernel": kernel.summary() if kernel is not None else {},
            "voice": {"store": voice.summary() if voice is not None else {},
                      "exemplars": voice.recent(5) if voice is not None else []},
            "relationship_kernel": relation.summary() if relation is not None else {},
            "boot": dict(getattr(life, "boot_packet", {}) or {}),
        }
    if op == "nervous_system":
        ns = getattr(life, "nervous_system", None)
        if ns is None:
            return {"ok": False, "error": "nervous system unavailable"}
        action = str(params.get("action") or "summary")
        extra: Dict[str, Any] = {}
        if action == "chain":
            extra["result"] = ns.chain(str(params.get("name") or ""),
                                       detail=str(params.get("detail") or ""))
        elif action == "reflex":
            extra["result"] = ns.reflex(str(params.get("name") or ""),
                                        detail=str(params.get("detail") or ""))
        elif action == "trace":
            extra["events"] = ns.trace(str(params.get("trace_id") or ""))
        elif action == "dead_letter":
            extra["dead_letter"] = ns.dead_letter(
                str(params.get("topic") or "manual"),
                str(params.get("detail") or ""), str(params.get("error") or ""))
        return {"ok": True, **extra, "nervous_system": ns.summary(),
                "state": life.state()}
    if op == "dynamics":
        engine = getattr(life, "dynamics", None)
        if engine is None:
            return {"ok": False, "error": "dynamics unavailable"}
        action = str(params.get("action") or "summary")
        cycle = None
        if action == "cycle":
            cycle = life._run_dynamics(  # noqa: SLF001
                str(params.get("text") or ""), str(params.get("role") or "user"),
                float(params.get("valence") or 0.0), float(params.get("salience") or 0.5),
            )
        return {"ok": True, "cycle": cycle, "dynamics": engine.summary(),
                "state": life.state()}
    if op == "narrative":
        engine = getattr(life, "narrative_engine", None)
        if engine is None:
            return {"ok": False, "error": "narrative engine unavailable"}
        action = str(params.get("action") or "summary")
        chapter = None
        if action in ("build", "force"):
            chapter = life._refresh_narrative(force=True)  # noqa: SLF001
        return {"ok": True, "chapter": chapter, "narrative_engine": engine.summary(),
                "state": life.state()}
    if op == "beliefs":
        store = getattr(life, "beliefs", None)
        if store is None:
            return {"ok": False, "error": "belief store unavailable"}
        action = str(params.get("action") or "summary")
        result: Any = None
        if action == "assert":
            result = store.assert_fact(
                params.get("subject"), params.get("predicate"), params.get("object"),
                source=str(params.get("source") or "self_inferred"),
                confidence=params.get("confidence"),
                at=float(params["at"]) if params.get("at") is not None else None,
                functional=params.get("functional") if isinstance(params.get("functional"), bool) else None,
                note=str(params.get("note") or ""),
            )
        elif action == "retract":
            result = store.retract(
                belief_id=str(params.get("belief_id") or ""),
                subject=str(params.get("subject") or ""),
                predicate=str(params.get("predicate") or ""),
                object_=str(params.get("object") or ""),
                reason=str(params.get("reason") or ""),
            )
        elif action == "as_of":
            result = store.as_of(float(params.get("ts") or 0.0))
        elif action in ("list", "active"):
            result = store.active(str(params.get("subject") or ""),
                                  str(params.get("predicate") or ""))
        elif action == "conflicts":
            result = store.unresolved_conflicts()
        return {"ok": True, "result": result, "beliefs": store.summary(),
                "state": life.state()}
    if op == "persona":
        engine = getattr(life, "persona_engine", None)
        if engine is None:
            return {"ok": False, "error": "persona engine unavailable"}
        action = str(params.get("action") or "summary")
        result: Any = None
        if action == "refresh":
            result = life._refresh_persona()  # noqa: SLF001
        elif action == "update":
            patch = params.get("character") if isinstance(params.get("character"), dict) else {
                key: params.get(key) for key in
                ("role", "bio", "likes", "dislikes", "traits", "speech_habits",
                 "quirks", "address_user", "interests") if key in params}
            result = engine.update_character(patch)
            life._refresh_persona()
        elif action == "rollback":
            result = engine.rollback(str(params.get("snapshot") or ""))
            if result.get("ok"):
                life._refresh_persona()
        elif action == "export":
            result = {"path": engine.export_markdown()}
        return {"ok": True, "result": result, "persona_engine": engine.summary(),
                "state": life.state()}
    if op == "agency":
        engine = getattr(life, "agency", None)
        if engine is None:
            return {"ok": False, "error": "agency engine unavailable"}
        action = str(params.get("action") or "summary")
        result: Any = None
        if action == "tick":
            result = life._agency_tick()  # noqa: SLF001
        elif action == "veto":
            goal_id = str(params.get("goal_id") or "")
            if not goal_id:
                current = (engine.summary().get("current") or {})
                goal_id = str(current.get("id") or "")
            result = engine.veto(goal_id, reason=str(params.get("reason") or ""))
        return {"ok": True, "result": result, "agency": engine.summary(),
                "state": life.state()}
    if op == "diary":
        engine = getattr(life, "diary", None)
        if engine is None:
            return {"ok": False, "error": "diary engine unavailable"}
        action = str(params.get("action") or "summary")
        result: Any = None
        if action == "refresh":
            result = life._refresh_diary()  # noqa: SLF001
        elif action == "get":
            result = engine.get(str(params.get("date") or ""))
        elif action == "list":
            result = [{"date": e.get("date"), "gist": e.get("gist"),
                       "updated_at": e.get("updated_at")} for e in engine.entries[-14:]]
        return {"ok": True, "result": result, "diary": engine.summary(),
                "state": life.state()}
    if op == "self_packet":
        return life.self_packet()
    if op == "body_v2":
        body2 = getattr(life, "body_v2", None)
        if body2 is None:
            return {"ok": False, "error": "body v2 unavailable"}
        action = str(params.get("action") or "summary")
        if action == "register_body":
            caps = params.get("capabilities") if isinstance(params.get("capabilities"), list) else None
            sensors = params.get("sensors") if isinstance(params.get("sensors"), list) else None
            effectors = params.get("effectors") if isinstance(params.get("effectors"), list) else None
            perms = params.get("permissions") if isinstance(params.get("permissions"), dict) else None
            body2.register_body(
                str(params.get("body_id") or ""), str(params.get("platform") or "unknown"),
                capabilities=caps, sensors=sensors, effectors=effectors,
                permissions=perms, risk=str(params.get("risk") or "host-authorized"),
                online=bool(params.get("online", True)),
            )
        elif action == "record_signal":
            body2.record_signal(
                str(params.get("kind") or "interoception"),
                float(params.get("intensity") or 0.5),
                source=str(params.get("source") or ""),
                body_id=str(params.get("body_id") or "dsh"),
                note=str(params.get("note") or ""),
            )
        return {"ok": True, "body_v2": body2.summary(), "state": life.state()}
    if op == "perceive":
        return life.perceive(
            params.get("text", ""),
            role=str(params.get("role") or "user"),
            intensity=float(params.get("intensity") or 0.6),
        )
    if op == "recall":
        return life.recall(str(params.get("query") or ""), int(params.get("limit") or 5))
    if op == "remember":
        return life.remember(
            str(params.get("text") or ""),
            kind=str(params.get("kind") or "episode"),
            subject=str(params.get("subject") or ""),
            predicate=str(params.get("predicate") or ""),
            obj=str(params.get("object") or ""),
            steps=params.get("steps") if isinstance(params.get("steps"), list) else None,
            source=str(params.get("source") or "self_inferred"),
        )
    if op == "reflect":
        return life.reflect(
            str(params.get("output") or ""),
            success=bool(params.get("success", True)),
            connection=bool(params.get("connection", False)),
        )
    if op == "boot":
        return life.boot(
            name=str(params.get("name") or ""),
            origin=str(params.get("origin") or ""),
            anchor=str(params.get("anchor") or ""),
        )
    if op == "tick":
        life.tick()
        return life.state()
    if op == "drift":
        intention = life.drift()
        return {"ok": True, "intention": intention, "state": life.state()}
    if op == "intent":
        return life.intent(force=bool(params.get("force")))
    if op == "decide":
        return life.decide(str(params.get("action") or ""))
    if op == "gate":
        return life.competence_gate(str(params.get("action") or ""))
    if op == "world":
        if str(params.get("mode") or "query") == "predict":
            return life.world_predict(str(params.get("entity") or ""), float(params.get("horizon") or 1.0))
        return life.world_query(str(params.get("query") or ""))
    if op == "meta":
        return life.meta_report()
    if op == "bond":
        hours = params.get("hours_away")
        return life.bond_summary(float(hours) if hours is not None else None)
    if op == "initiative":
        return life.initiative(spoken=bool(params.get("spoken")))
    if op == "advance":
        return life.advance(float(params.get("hours") or 1.0))
    if op == "commit":
        return life.commit(
            drive=str(params.get("drive") or ""),
            summary=str(params.get("summary") or ""),
            intention=params.get("intention") if isinstance(params.get("intention"), dict) else None,
            due=parse_due(params.get("due")),
        )
    if op == "close":
        return life.close_commitment(
            str(params.get("id") or ""),
            outcome=str(params.get("outcome") or "done"),
            note=str(params.get("note") or ""),
        )
    if op == "assess":
        return life.assess(str(params.get("domain") or ""))
    if op == "attribute":
        return life.attribute(
            str(params.get("event") or ""),
            did_i_cause=bool(params.get("did_i_cause", True)),
            confidence=float(params.get("confidence") or 0.7),
        )
    if op == "check_value":
        return life.check_value(str(params.get("action") or ""))
    if op == "tool_predict":
        return life.tool_predict(params)
    if op == "tool_verify":
        return life.tool_verify(params)
    if op == "kernels":
        if life.kernels is None:
            return {"ok": False, "error": "kernel registry unavailable"}
        life._refresh_loop()  # noqa: SLF001
        return {"ok": True, **life.kernels.snapshot()}
    if op == "bus":
        if life.bus is None:
            return {"ok": False, "error": "bus unavailable"}
        return {"ok": True, **life.bus.summary(), "recent": life.bus.replay(int(params.get("limit") or 10))}
    if op == "workspace":
        return {"ok": True, "workspace": life._refresh_workspace()}  # noqa: SLF001
    if op == "consolidate":
        return life.consolidate()
    if op == "forget":
        return life.forget()
    if op == "vault":
        return life.vault_op(params)
    if op == "shutdown":
        return {"ok": True, "bye": True}
    raise ValueError(f"unknown op: {op}")


def _tool_args_dict(value: Any) -> Dict[str, Any]:
    """Tool hooks may deliver args as a dict or a JSON string."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except Exception:  # noqa: BLE001
            pass
    return {}


def main() -> int:
    parser = argparse.ArgumentParser(description="LAAP sidecar (JSONL over stdio)")
    parser.add_argument("--root", default=os.environ.get("LAAP_ROOT", "/root/workspace/laap-AGI"))
    parser.add_argument(
        "--state-dir", default=os.environ.get("LAAP_STATE_DIR", str(Path.home() / ".laap"))
    )
    parser.add_argument("--name", default=os.environ.get("LAAP_NAME", ""))
    parser.add_argument("--archetype", default=os.environ.get("LAAP_ARCHETYPE", ""))
    parser.add_argument("--origin", default=os.environ.get("LAAP_ORIGIN", ""))
    parser.add_argument("--anchor", default=os.environ.get("LAAP_ANCHOR", ""))
    parser.add_argument("--self-model", default="")
    parser.add_argument(
        "--identity-agent",
        default=os.environ.get("LAAP_IDENTITY_AGENT", ""),
        help="LAIP agent id to claim as this lifeform's identity (empty = origin anchor only)",
    )
    parser.add_argument(
        "--client-root",
        default=os.environ.get("LAAP_CLIENT_ROOT", "/root/workspace/laap-client-core"),
        help="LAAP client core checkout (enables the encrypted memory vault)",
    )
    parser.add_argument("--vault-path", default=os.environ.get("LAAP_VAULT_PATH", ""))
    parser.add_argument(
        "--model-id", default=os.environ.get("LAAP_MODEL_ID", ""),
        help="model/provider label recorded on stream frames (not part of identity)",
    )
    parser.add_argument(
        "--session-id", default=os.environ.get("LAAP_SESSION_ID", ""),
        help="session label recorded on stream frames",
    )
    parser.add_argument(
        "--vault-passphrase",
        default=os.environ.get("LAAP_VAULT_PASSPHRASE", "laap-local"),
        help="passphrase for the encrypted memory vault",
    )
    args = parser.parse_args()

    try:
        life = build_lifeform(args)
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        print(json.dumps({"ok": False, "error": f"startup failed: {exc}"}, ensure_ascii=False))
        sys.stdout.flush()
        return 1

    # ── 身体接口：外部模块（NapCat / 无障碍桥 / 视频流水线）经回环 HTTP 和内核说话 ──
    body_port = int(os.environ.get("LAAP_BODY_PORT") or 8791)
    if body_port:
        try:
            from laap_body_http import start_body_server

            def _body_action(action: str, result: str):
                ok = str(result) == "ok"
                try:
                    cap = life.body.capability_for_tool(str(action)) or str(action)
                    life.body.record_action(cap, success=bool(ok))
                except Exception:  # noqa: BLE001
                    pass
                return {"action": action, "result": "ok" if ok else "fail"}

            _server = start_body_server(
                {
                    "state": life.state,
                    "intent": lambda: life.intent(force=False),
                    "ingest": lambda peer, text: life.perceive(text, role="user"),
                    "drift": life.drift,
                    "body_action": _body_action,
                    "purpose_dispatch": lambda channel, topic: life.purpose.dispatch(channel, topic),
                    "purpose_resolve": lambda item_id, accepted, note: life.purpose.resolve(item_id, accepted, note),
                },
                port=body_port,
            )
            if _server is not None:
                log(f"body http listening on 127.0.0.1:{_server.port_actual}")
        except Exception as exc:  # noqa: BLE001
            log("body http failed:", repr(exc))

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        request_id = request.get("id")
        op = str(request.get("op") or "")
        params = request.get("params") if isinstance(request.get("params"), dict) else {}
        try:
            result = dispatch(life, op, params)
            response = {"id": request_id, "ok": True, "data": result}
            if op == "shutdown":
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                try:
                    life.mark_sleep()
                except Exception:  # noqa: BLE001
                    pass
                life._save(force=True)  # noqa: SLF001
                if getattr(life, "kernel_shadow", None) is not None:
                    life.kernel_shadow.close()
                return 0
        except Exception as exc:  # noqa: BLE001
            log("op failed:", op, repr(exc))
            response = {"id": request_id, "ok": False, "error": str(exc)}
        try:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        except Exception:  # noqa: BLE001
            return 0
    try:
        life.mark_sleep()
    except Exception:  # noqa: BLE001
        pass
    life._save(force=True)  # noqa: SLF001
    if getattr(life, "kernel_shadow", None) is not None:
        life.kernel_shadow.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
