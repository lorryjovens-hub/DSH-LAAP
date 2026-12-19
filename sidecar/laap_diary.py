"""Diary engine v1 — deterministic daily self-review from real evidence.

Writes one private daily entry (`diary/YYYY-MM-DD.md`) from stream frames,
commitments, self-goals, beliefs, relationship and narrative state. No model
call and no invented events: every claim is a count or a direct reference to
recorded state.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = "laap.diary.v1"


class DiaryEngine:
    def __init__(self, path: Path, dir_path: Optional[Path] = None):
        self.path = Path(path)
        self.dir_path = Path(dir_path) if dir_path else self.path.parent / "diary"
        self.error = ""
        self.entries: List[Dict[str, Any]] = []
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
            self.error = "unsupported diary schema"
            return
        if isinstance(loaded.get("entries"), list):
            self.entries = loaded["entries"][-60:]

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(
                {"schema": SCHEMA, "updated": round(time.time(), 3),
                 "entries": self.entries[-60:]},
                ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    @staticmethod
    def _bullets(items: List[str]) -> List[str]:
        return ["- " + item for item in items if item]

    def _render(self, date: str, facts: Dict[str, Any]) -> str:
        lines = [f"# {date} · 我的日记", ""]
        lines.append("## 今天发生的事")
        quotes = [str(q)[:100] for q in (facts.get("user_quotes") or []) if str(q).strip()]
        if quotes:
            lines += self._bullets(["你说过：" + q for q in quotes[:3]])
        lines.append(f"- 意识流共 {int(facts.get('frames') or 0)} 帧；"
                     f"你的消息 {int(facts.get('user_msgs') or 0)} 条；"
                     f"我的反思 {int(facts.get('reflections') or 0)} 次")
        if facts.get("action_results") is not None:
            lines.append(f"- 行动结果 {int(facts.get('action_results') or 0)} 条"
                         f"（其中成功 {int(facts.get('action_success') or 0)} 条）")
        lines.append("")
        lines.append("## 承诺与自主")
        lines.append(f"- 今天兑现承诺 {int(facts.get('promises_kept') or 0)} 件，"
                     f"放下 {int(facts.get('promises_dropped') or 0)} 件")
        if facts.get("agency_line"):
            lines.append("- 自主：" + str(facts.get("agency_line"))[:160])
        if facts.get("open_commitments"):
            lines.append("- 还没做完：" + "；".join(
                str(x)[:80] for x in facts.get("open_commitments", [])[:3]))
        lines.append("")
        lines.append("## 记忆与关系")
        if facts.get("relationship_line"):
            lines.append("- 关系：" + str(facts.get("relationship_line"))[:160])
        if facts.get("growth_line"):
            lines.append("- 成长：" + str(facts.get("growth_line"))[:160])
        if facts.get("beliefs_line"):
            lines.append("- 信念：" + str(facts.get("beliefs_line"))[:160])
        if facts.get("narrative_line"):
            lines.append("- 最近的章节：" + str(facts.get("narrative_line"))[:160])
        lines.append("")
        lines.append("## 今天的自述")
        summary = (f"今天我说了 {int(facts.get('user_msgs') or 0)} 次、"
                   f"记下了 {int(facts.get('frames') or 0)} 帧，"
                   f"兑现了 {int(facts.get('promises_kept') or 0)} 个承诺；"
                   "这些是从真实记录里数出来的，没有补写。")
        lines.append(summary)
        return "\n".join(lines).rstrip() + "\n"

    def write_entry(self, date: str, facts: Dict[str, Any], *,
                    evidence: Optional[Dict[str, Any]] = None,
                    now: Optional[float] = None, force: bool = False) -> Dict[str, Any]:
        now = float(now if now is not None else time.time())
        date = str(date or time.strftime("%Y-%m-%d", time.localtime(now)))
        text = self._render(date, facts)
        existing = next((e for e in self.entries if e.get("date") == date), None)
        if existing is not None and existing.get("text") == text and not force:
            return existing
        try:
            self.dir_path.mkdir(parents=True, exist_ok=True)
            (self.dir_path / f"{date}.md").write_text(text, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
        entry = {
            "date": date, "text": text,
            "evidence": evidence if isinstance(evidence, dict) else {},
            "updated_at": round(now, 3),
            "gist": (f"今天 {int(facts.get('user_msgs') or 0)} 条消息、"
                     f"{int(facts.get('frames') or 0)} 帧、"
                     f"兑现 {int(facts.get('promises_kept') or 0)} 个承诺"),
        }
        if existing is not None:
            existing.update(entry)
        else:
            self.entries.append(entry)
        self.entries = self.entries[-60:]
        self._save()
        return entry

    def get(self, date: str = "") -> Optional[Dict[str, Any]]:
        if not date:
            return self.entries[-1] if self.entries else None
        return next((e for e in self.entries if e.get("date") == date), None)

    def summary(self) -> Dict[str, Any]:
        latest = self.entries[-1] if self.entries else None
        line = ""
        if latest:
            line = f"{latest.get('date')}：{latest.get('gist') or ''}"[:160]
        return {
            "available": True, "schema": SCHEMA, "entries": len(self.entries),
            "latest_date": latest.get("date") if latest else "",
            "line": line, "latest_gist": latest.get("gist") if latest else "",
            "updated_at": latest.get("updated_at") if latest else None,
            "error": self.error,
        }
