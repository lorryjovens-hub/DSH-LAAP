"""Voice Kernel support: approved voice exemplars + heuristic style check.

The voice contract itself lives in IdentityKernel (persistent, digest-sealed).
This module owns the mutable-but-user-controlled exemplar bank and an offline
style check. It never calls a model and never rewrites an answer by itself;
a host adapter may use ``check_style`` after generation when it supports
post-checks.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


class VoiceStore:
    """Append-only bank of approved voice exemplars (for style anchoring)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.exemplars: List[Dict[str, Any]] = []
        self.error = ""
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(item, dict) and item.get("text"):
                    self.exemplars.append(item)
            self.exemplars = self.exemplars[-100:]
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    def add(self, text: str, *, context: str = "", source: str = "self") -> Optional[Dict[str, Any]]:
        text = str(text or "").strip()
        if len(text) < 4:
            return None
        if any(item.get("text") == text for item in self.exemplars):
            return None
        entry = {"text": text[:600], "context": str(context or "")[:120],
                 "source": str(source or "self")[:40], "at": round(time.time(), 3)}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
            self.exemplars = (self.exemplars + [entry])[-100:]
            return entry
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return None

    def recent(self, limit: int = 5) -> List[Dict[str, Any]]:
        return list(self.exemplars[-max(1, min(20, int(limit or 5))):])

    def summary(self) -> Dict[str, Any]:
        return {"available": True, "schema": "laap.voice.v1",
                "exemplars": len(self.exemplars), "error": self.error}


def check_style(text: str, spec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Lightweight post-generation style check (no model/network)."""
    text = str(text or "")
    spec = spec if isinstance(spec, dict) else {}
    banned = list(spec.get("avoid") or [])
    canned = ["作为一个AI", "作为人工智能", "我理解你的感受", "希望这对你有帮助",
              "很抱歉给您带来不便", "AI助手"]
    issues: List[str] = []
    for phrase in canned:
        if phrase in text:
            issues.append(f"模板化表达：{phrase}")
    for phrase in banned:
        if phrase and phrase in text:
            issues.append(f"风格禁止项：{phrase}")
    if len(text) > 4000:
        issues.append("单次回复过长")
    emojis = sum(1 for ch in text if ord(ch) >= 0x1F300)
    if emojis > 12:
        issues.append("表情过多")
    return {"ok": not issues, "issues": issues, "length": len(text)}
