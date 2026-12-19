"""Model-independent Identity Kernel and Voice contract.

The kernel is the persistent "who" that a swappable model must read:
name/origin/anchor, static values, stable boundaries, a voice contract and a
relationship contract. It is persisted separately from the model, carries a
version + digest, and reports mismatch instead of silently adopting a new name
or anchor when a client starts with different arguments.

A changed model or client may change *how* a sentence is generated; it must not
silently change the identity, style contract or relationship contract stored
here.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = "laap.identity.v1"

DEFAULT_VOICE: Dict[str, Any] = {
    "principles": [
        "先给判断，再展开",
        "短句、口语化、有节奏",
        "不谄媚、不空洞、不编造",
        "不确定就直说，先小步验证",
        "主动但不越界",
    ],
    "pace": "快一点",
    "tone": "有起伏",
    "address_user": "朋友",
    "avoid": ["口号式夸张", "过度道歉", "假装亲历或假装记得"],
}

DEFAULT_BOUNDARIES: List[str] = [
    "不冒充拥有真实身体体验或真实情绪",
    "不编造未发生的记忆、工具调用或核验结果",
    "不越过宿主授权执行工具、交付或对外发送",
    "不确定时先声明不确定或追问，不硬答",
]

DEFAULT_RELATIONSHIP_CONTRACT: Dict[str, Any] = {
    "continuity": "身份/关系/风格由 LAAP 内核持有，模型只是可替换的推理与表达层",
    "ownership": "用户拥有记忆与关系数据，可导出/迁移",
    "no_silent_reset": True,
    "no_fabrication": True,
    "consent": "不越过宿主授权执行工具或交付",
}


def canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def contract_digest(contract: Dict[str, Any]) -> str:
    body = {key: value for key, value in contract.items() if key != "digest"}
    return hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()


class IdentityKernel:
    """Versioned, digests-protected identity/voice contract."""

    def __init__(self, path: Path, *, persona: Optional[Dict[str, Any]] = None,
                 identity: Optional[Dict[str, Any]] = None,
                 values: Optional[List[Dict[str, Any]]] = None,
                 voice: Optional[Dict[str, Any]] = None):
        self.path = Path(path)
        self.contract: Dict[str, Any] = {}
        self.error = ""
        self.tampered = False
        self.mismatch: List[str] = []
        self._provided = {"persona": persona or {}, "identity": identity or {},
                          "values": values, "voice": voice}
        self._load_or_create()

    def _default_contract(self) -> Dict[str, Any]:
        persona = self._provided.get("persona") or {}
        identity = self._provided.get("identity") or {}
        values = self._provided.get("values")
        if not isinstance(values, list):
            try:
                from laap_self import VALUES  # noqa: WPS433
                values = VALUES
            except Exception:  # noqa: BLE001
                values = []
        values_out = []
        for item in values or []:
            if isinstance(item, dict):
                values_out.append({
                    "id": str(item.get("id") or item.get("name") or "")[:40],
                    "name": str(item.get("name") or item.get("id") or "")[:40],
                    "weight": round(float(item.get("weight") or 0.5), 2),
                    "rule": str(item.get("rule") or "")[:160],
                })
        voice_spec = dict(DEFAULT_VOICE)
        override = self._provided.get("voice")
        if isinstance(override, dict):
            voice_spec.update({key: val for key, val in override.items() if val})
        contract = {
            "schema": SCHEMA,
            "version": 1,
            "name": persona.get("name") or "LAAP",
            "archetype": persona.get("archetype") or "",
            "origin": persona.get("origin") or "",
            "born_at": persona.get("born_at") or "",
            "anchor": identity.get("anchor") or persona.get("anchor") or "",
            "anchor_fingerprint": identity.get("anchor_fingerprint") or "",
            "values": values_out,
            "boundaries": list(DEFAULT_BOUNDARIES),
            "voice": voice_spec,
            "relationship_contract": dict(DEFAULT_RELATIONSHIP_CONTRACT),
            "model_policy": "model is replaceable; identity/relationship/voice kernel persists",
            "no_silent_reset": True,
            "created_at": round(time.time(), 3),
        }
        contract["digest"] = contract_digest(contract)
        return contract

    def _load_or_create(self) -> None:
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                self.error = repr(exc)
                self.contract = self._default_contract()
                return
            if not isinstance(loaded, dict) or loaded.get("schema") != SCHEMA:
                self.error = "unsupported identity kernel schema"
                self.contract = self._default_contract()
                return
            expected = str(loaded.get("digest") or "")
            self.tampered = expected != contract_digest(loaded)
            if self.tampered:
                self.error = "identity kernel digest mismatch (file edited?)"
            self.contract = loaded
            self._check_mismatch()
            return
        self.contract = self._default_contract()
        self._save()

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.contract, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    def _check_mismatch(self) -> None:
        persona = self._provided.get("persona") or {}
        identity = self._provided.get("identity") or {}
        name = str(self.contract.get("name") or "")
        anchor = str(self.contract.get("anchor") or "")
        given_name = str(persona.get("name") or "")
        given_anchor = str(identity.get("anchor") or persona.get("anchor") or "")
        if given_name and given_name != name:
            self.mismatch.append(f"name {given_name!r} != kernel {name!r}")
        if given_anchor and anchor and given_anchor != anchor:
            self.mismatch.append("anchor differs from identity kernel")

    def update_voice(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        """Explicit user-level voice change; increments version and reseals digest."""
        voice = dict(self.contract.get("voice") or {})
        for key, value in (patch or {}).items():
            if value is not None:
                voice[key] = value
        self.contract["voice"] = voice
        self.contract["version"] = int(self.contract.get("version") or 1) + 1
        self.contract["updated_at"] = round(time.time(), 3)
        self.contract["digest"] = contract_digest(self.contract)
        self.tampered = False
        self._save()
        return dict(self.contract)

    def voice_line(self) -> str:
        voice = self.contract.get("voice") or {}
        principles = "；".join(str(x) for x in (voice.get("principles") or [])[:5])
        return (f"称呼用户「{voice.get('address_user') or '朋友'}」；"
                f"节奏：{voice.get('pace') or '—'}；语气：{voice.get('tone') or '—'}；"
                f"原则：{principles}")

    def summary(self) -> Dict[str, Any]:
        contract = self.contract
        return {
            "available": bool(contract), "schema": contract.get("schema"),
            "version": contract.get("version"), "name": contract.get("name"),
            "anchor": contract.get("anchor"),
            "digest": str(contract.get("digest") or "")[:16],
            "tampered": self.tampered, "mismatch": list(self.mismatch),
            "error": self.error, "voice_line": self.voice_line(),
            "values_line": " > ".join(
                f"{v.get('name')}({v.get('weight')})" for v in (contract.get("values") or [])
            ),
            "boundaries": list(contract.get("boundaries") or [])[:4],
        }
