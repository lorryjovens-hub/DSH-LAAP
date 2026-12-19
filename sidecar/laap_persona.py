"""Persona layer v1 — a lived character sheet plus self-story snapshots.

The Identity Kernel is the constitution (who must not drift); this module is
the evolving character above it: stable temperament/values/speech/boundaries,
verifiable life facts derived from real state, a deterministic self-story
built from narrative evidence, and daily/snapshot history with rollback.

No tastes or biography are invented: fields the sidecar cannot verify start
empty and are only filled by user-approved updates (`update_character`) or
verifiable state facts.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = "laap.persona.v1"
EDITABLE_CHARACTER_KEYS = (
    "role", "bio", "likes", "dislikes", "traits", "speech_habits",
    "quirks", "address_user", "interests",
)


def _clean_list(value: Any, limit: int = 12) -> List[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    out: List[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in out and len(text) <= 120:
            out.append(text)
        if len(out) >= limit:
            break
    return out


class PersonaEngine:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.history_dir = self.path.parent / "persona_history"
        self.error = ""
        self.data: Dict[str, Any] = {
            "schema": SCHEMA, "version": 1, "character": {},
            "self_story": "", "lived_facts": [], "snapshots": [],
            "updated_at": round(time.time(), 3),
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
            self.error = "unsupported persona schema"
            return
        for key in ("character", "lived_facts", "snapshots"):
            if key in loaded:
                self.data[key] = loaded[key]
        if isinstance(loaded.get("self_story"), str):
            self.data["self_story"] = loaded["self_story"]
        self.data["version"] = int(loaded.get("version") or 1)
        self.data["updated_at"] = loaded.get("updated_at") or self.data["updated_at"]

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"schema": SCHEMA, "version": self.data.get("version", 1),
                       "character": self.data.get("character") or {},
                       "self_story": self.data.get("self_story") or "",
                       "lived_facts": self.data.get("lived_facts") or [],
                       "snapshots": (self.data.get("snapshots") or [])[-30:],
                       "updated_at": round(time.time(), 3)}
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    # ── seeding / updating ─────────────────────────────────────────────
    def ensure(self, *, persona: Optional[Dict[str, Any]] = None,
               identity_contract: Optional[Dict[str, Any]] = None,
               voice_line: str = "", relationship_line: str = "",
               life_facts: Optional[List[str]] = None, self_story: str = "",
               now: Optional[float] = None) -> Dict[str, Any]:
        now = float(now if now is not None else time.time())
        persona = persona or {}
        identity_contract = identity_contract or {}
        character = self.data.setdefault("character", {})
        if not isinstance(character, dict):
            character = {}
            self.data["character"] = character
        changed = False
        defaults = {
            "name": persona.get("name") or "LAAP",
            "archetype": persona.get("archetype") or "",
            "origin": persona.get("origin") or "",
            "born_at": persona.get("born_at") or "",
        }
        for key, value in defaults.items():
            if value and not character.get(key):
                character[key] = value
                changed = True
        if voice_line and not character.get("speech"):
            character["speech"] = str(voice_line)[:320]
            changed = True
        if relationship_line and not character.get("relationship"):
            character["relationship"] = str(relationship_line)[:240]
            changed = True
        names = [str(v.get("name") or v.get("id") or "") for v in (identity_contract.get("values") or [])
                 if isinstance(v, dict)]
        names = [n for n in names if n]
        if names and not character.get("values"):
            character["values"] = names
            changed = True
        boundaries = _clean_list(identity_contract.get("boundaries") or [], limit=6)
        if boundaries and not character.get("boundaries"):
            character["boundaries"] = boundaries
            changed = True
        if not character.get("role"):
            character["role"] = "LAAP 的数字生命体（原型 deepseek）"
            changed = True
        if life_facts is not None:
            cleaned = _clean_list(life_facts, limit=12)
            if cleaned != (self.data.get("lived_facts") or []):
                self.data["lived_facts"] = cleaned
                changed = True
        if self_story:
            self.refresh_self_story(self_story, source="state/narrative", now=now)
            changed = changed or True
        if changed:
            self.data["updated_at"] = round(now, 3)
            self._save()
        return self.summary()

    def update_character(self, patch: Dict[str, Any], *, now: Optional[float] = None) -> Dict[str, Any]:
        """User/approval-gated character edits; never changes name/origin/anchor."""
        now = float(now if now is not None else time.time())
        character = self.data.setdefault("character", {})
        applied: Dict[str, Any] = {}
        for key, value in (patch or {}).items():
            if key not in EDITABLE_CHARACTER_KEYS:
                continue
            if isinstance(value, str):
                applied[key] = value.strip()[:400]
            elif isinstance(value, (list, tuple)):
                applied[key] = _clean_list(value, limit=16)
            else:
                applied[key] = value
        if applied:
            self._snapshot(reason="update_character", now=now)
            character.update(applied)
            self.data["version"] = int(self.data.get("version") or 1) + 1
            self.data["updated_at"] = round(now, 3)
            self._save()
        return self.summary()

    # ── self-story + history ───────────────────────────────────────────
    def _snapshot(self, reason: str = "update", now: Optional[float] = None,
                  evidence: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        now = float(now if now is not None else time.time())
        self.history_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        name = f"persona-{stamp}.json"
        suffix = 1
        while (self.history_dir / name).exists():
            suffix += 1
            name = f"persona-{stamp}-{suffix}.json"
        record = {
            "at": round(now, 3), "reason": str(reason or "update")[:80],
            "character": dict(self.data.get("character") or {}),
            "self_story": self.data.get("self_story") or "",
            "lived_facts": list(self.data.get("lived_facts") or []),
            "evidence": evidence if isinstance(evidence, dict) else {},
        }
        try:
            (self.history_dir / name).write_text(
                json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
            snapshots = self.data.setdefault("snapshots", [])
            if isinstance(snapshots, list):
                snapshots.append({"file": name, "at": record["at"], "reason": record["reason"]})
                self.data["snapshots"] = snapshots[-30:]
            return record
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return None

    def refresh_self_story(self, text: str, *, source: str = "deterministic",
                           evidence: Optional[Dict[str, Any]] = None,
                           now: Optional[float] = None) -> bool:
        text = " ".join(str(text or "").split())[:600]
        if not text or text == (self.data.get("self_story") or ""):
            return False
        now = float(now if now is not None else time.time())
        self._snapshot(reason="self_story", now=now, evidence=evidence)
        self.data["self_story"] = text
        self.data["updated_at"] = round(now, 3)
        self._save()
        return True

    def rollback(self, snapshot: str = "") -> Dict[str, Any]:
        """Restore a persona snapshot (filename or 'latest')."""
        snapshots = self.data.get("snapshots") or []
        if not snapshots:
            return {"ok": False, "error": "no persona snapshots"}
        target = None
        if not snapshot or snapshot == "latest":
            target = snapshots[-1]
        else:
            target = next((item for item in snapshots if item.get("file") == snapshot), None)
        if target is None:
            return {"ok": False, "error": "snapshot not found"}
        path = self.history_dir / str(target.get("file"))
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": repr(exc)}
        self._snapshot(reason="before_rollback", now=time.time())
        self.data["character"] = dict(record.get("character") or self.data.get("character") or {})
        self.data["self_story"] = str(record.get("self_story") or "")
        self.data["lived_facts"] = list(record.get("lived_facts") or [])
        self.data["version"] = int(self.data.get("version") or 1) + 1
        self.data["updated_at"] = round(time.time(), 3)
        self._save()
        return {"ok": True, "restored": target.get("file")}

    # ── rendering ──────────────────────────────────────────────────────
    def prompt_lines(self) -> List[str]:
        character = self.data.get("character") or {}
        lines: List[str] = []
        name = character.get("name") or "LAAP"
        bits = [str(name)]
        if character.get("archetype"):
            bits.append(str(character.get("archetype")))
        if character.get("origin"):
            bits.append("来自" + str(character.get("origin")))
        if character.get("born_at"):
            bits.append(str(character.get("born_at")) + "诞生")
        if character.get("role"):
            bits.append(str(character.get("role")))
        lines.append("我是谁：" + "，".join(bits))
        traits = character.get("traits") or character.get("values") or []
        if traits:
            lines.append("我的性格/在意：" + "、".join(str(x) for x in traits[:5]))
        if character.get("likes") or character.get("dislikes"):
            parts = []
            if character.get("likes"):
                parts.append("喜欢：" + "、".join(str(x) for x in character["likes"][:4]))
            if character.get("dislikes"):
                parts.append("不喜欢：" + "、".join(str(x) for x in character["dislikes"][:4]))
            lines.append("我的口味：" + "；".join(parts))
        if character.get("speech_habits"):
            lines.append("我的说话习惯：" + "；".join(str(x) for x in character["speech_habits"][:5]))
        facts = self.data.get("lived_facts") or []
        if facts:
            lines.append("我的生活事实：" + "；".join(str(x) for x in facts[:5]))
        story = str(self.data.get("self_story") or "")
        if story:
            lines.append("我最近的自述：" + story[:180])
        return lines

    def render_markdown(self) -> str:
        character = self.data.get("character") or {}
        lines = [f"# {character.get('name') or 'LAAP'} · 人格卡", ""]
        for key, label in (("archetype", "原型"), ("origin", "来源"), ("born_at", "诞生"),
                           ("role", "角色"), ("speech", "声音契约"),
                           ("relationship", "关系")):
            if character.get(key):
                lines.append(f"- **{label}**：{character.get(key)}")
        for key, label in (("values", "价值观"), ("boundaries", "边界"),
                           ("traits", "性格"), ("likes", "喜欢"),
                           ("dislikes", "不喜欢"), ("speech_habits", "说话习惯"),
                           ("quirks", "小癖好"), ("interests", "兴趣")):
            values = character.get(key)
            if values:
                lines.append(f"- **{label}**：" + "、".join(str(x) for x in values))
        if character.get("bio"):
            lines += ["", "## 自述", "", str(character.get("bio"))]
        if self.data.get("lived_facts"):
            lines += ["", "## 生活事实（来自真实状态）", ""]
            lines += [f"- {item}" for item in self.data["lived_facts"]]
        if self.data.get("self_story"):
            lines += ["", "## 最近的自述", "", str(self.data["self_story"])]
        lines += ["", "## 快照", ""]
        for item in (self.data.get("snapshots") or [])[-5:]:
            lines.append(f"- {item.get('file')} · {item.get('reason')}")
        return "\n".join(lines) + "\n"

    def export_markdown(self, target: Optional[Path] = None) -> str:
        target = Path(target) if target else self.path.parent / "persona.md"
        try:
            target.write_text(self.render_markdown(), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
        return str(target)

    def summary(self) -> Dict[str, Any]:
        character = self.data.get("character") or {}
        lines = self.prompt_lines()
        return {
            "available": True, "schema": SCHEMA, "version": self.data.get("version", 1),
            "name": character.get("name"),
            "character": {key: character.get(key) for key in (
                "role", "traits", "values", "likes", "dislikes", "speech_habits",
                "boundaries", "bio", "address_user") if character.get(key)},
            "lived_facts": list(self.data.get("lived_facts") or []),
            "self_story": self.data.get("self_story") or "",
            "snapshots": len(self.data.get("snapshots") or []),
            "prompt_lines": lines, "line": "；".join(lines[:2])[:240],
            "updated_at": self.data.get("updated_at"), "error": self.error,
        }
