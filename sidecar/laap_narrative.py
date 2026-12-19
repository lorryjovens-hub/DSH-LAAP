"""Self-narrative chapters built from the Conscious Stream + verified outcomes.

Chapters are deterministic summaries of real frames (not model self-report):
counts, recent topics, actions/verifications, reflections, open loops, model
metadata. Every chapter stores evidence frame sequence numbers, so the story
can be traced back to the stream. Optional model polishing is deliberately not
implemented here to avoid self-report contaminating the narrative.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = "laap.narrative.v1"
MIN_FRAMES = 6
MAX_CHAPTERS = 20


class NarrativeEngine:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.error = ""
        self.chapters: List[Dict[str, Any]] = []
        self.current_id: Optional[str] = None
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
            self.error = "unsupported narrative schema"
            return
        self.chapters = [c for c in (loaded.get("chapters") or []) if isinstance(c, dict)][-MAX_CHAPTERS:]
        self.current_id = loaded.get("current_id")

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"schema": SCHEMA, "updated": round(time.time(), 3),
                       "chapters": self.chapters[-MAX_CHAPTERS:],
                       "current_id": self.current_id}
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    def last_seq(self) -> int:
        if not self.chapters:
            return 0
        return int(self.chapters[-1].get("last_seq") or 0)

    def build(self, stream: Any, *, commitments: Optional[List[Dict[str, Any]]] = None,
              pending: str = "", force: bool = False, now: Optional[float] = None,
              model_id: str = "") -> Optional[Dict[str, Any]]:
        """Build a chapter from new non-summary frames if enough arrived."""
        now = float(now if now is not None else time.time())
        frames = [f for f in stream.recent(limit=100)
                  if isinstance(f, dict) and int(f.get("seq") or 0) > self.last_seq()
                  and f.get("kind") not in ("summary", "dynamics.cycle")]
        if not frames:
            return None
        if not force and len(frames) < MIN_FRAMES:
            return None
        frames.sort(key=lambda f: int(f.get("seq") or 0))
        first_ts = float(frames[0].get("ts") or now)
        last_ts = float(frames[-1].get("ts") or now)
        kinds: Dict[str, int] = {}
        user_texts: List[str] = []
        tools: List[Dict[str, Any]] = []
        reflections: List[str] = []
        model_ids = set()
        for frame in frames:
            kind = str(frame.get("kind") or "event")
            kinds[kind] = kinds.get(kind, 0) + 1
            if frame.get("model_id"):
                model_ids.add(str(frame["model_id"]))
            content = str(frame.get("content") or "")
            if kind == "perception.user":
                user_texts.append(content)
            elif kind == "action.result":
                meta = frame.get("meta") if isinstance(frame.get("meta"), dict) else {}
                tools.append({"tool": meta.get("tool"), "success": bool(meta.get("success")),
                              "independent": bool(meta.get("independent"))})
            elif kind == "reflection":
                reflections.append(content)
        commitments = [item for item in (commitments or []) if isinstance(item, dict)]
        open_loops = [str(item.get("summary") or item.get("action") or "")[:100]
                      for item in commitments[:3]
                      if (item.get("summary") or item.get("action"))]
        if pending:
            open_loops.append(str(pending)[:100])
        successes = sum(1 for item in tools if item.get("success"))
        verified = sum(1 for item in tools if item.get("independent"))
        n_user = int(kinds.get("perception.user", 0))
        n_reflect = len(reflections)
        recent_topic = user_texts[-1][:70] if user_texts else (reflections[-1][:70] if reflections else "—")
        start_label = time.strftime("%m-%d", time.localtime(first_ts))
        end_label = time.strftime("%m-%d", time.localtime(last_ts))
        index = len(self.chapters) + 1
        title = f"第{index}章 · {start_label}–{end_label}"
        parts = [f"这段时间有 {n_user} 次用户对话、{len(tools)} 次行动"
                 f"（成功 {successes}，独立核验 {verified}）、{n_reflect} 次反思。"]
        if recent_topic and recent_topic != "—":
            parts.append(f"最近谈到：{recent_topic}")
        if open_loops:
            parts.append("未完成：" + "；".join(open_loops))
        if model_ids:
            parts.append("涉及模型：" + ", ".join(sorted(model_ids)[:3]))
        chapter = {
            "id": f"ch-{int(now * 1000)}-{index}",
            "title": title,
            "summary": " ".join(parts),
            "created_at": round(now, 3),
            "first_ts": round(first_ts, 3), "last_ts": round(last_ts, 3),
            "first_seq": int(frames[0].get("seq") or 0),
            "last_seq": int(frames[-1].get("seq") or 0),
            "frame_count": len(frames),
            "evidence": {
                "frame_seqs": [int(f.get("seq") or 0) for f in frames],
                "kinds": kinds,
                "actions": tools[-8:],
                "reflections": reflections[-3:],
            },
            "open_loops": open_loops,
            "model_ids": sorted(model_ids),
            "source": "deterministic",
            "model_id": str(model_id or ""),
        }
        self.chapters = (self.chapters + [chapter])[-MAX_CHAPTERS:]
        self.current_id = chapter["id"]
        self._save()
        return chapter

    def current(self) -> Optional[Dict[str, Any]]:
        if not self.chapters:
            return None
        for chapter in reversed(self.chapters):
            if chapter.get("id") == self.current_id:
                return chapter
        return self.chapters[-1]

    def current_line(self) -> str:
        chapter = self.current()
        if not chapter:
            return ""
        return f"{chapter.get('title')}：{str(chapter.get('summary') or '')[:160]}"

    def summary(self) -> Dict[str, Any]:
        chapter = self.current()
        return {
            "available": True, "schema": SCHEMA, "chapters": len(self.chapters),
            "current": {
                "id": chapter.get("id"), "title": chapter.get("title"),
                "summary": chapter.get("summary"), "first_seq": chapter.get("first_seq"),
                "last_seq": chapter.get("last_seq"), "frame_count": chapter.get("frame_count"),
                "open_loops": chapter.get("open_loops"), "source": chapter.get("source"),
            } if chapter else None,
            "line": self.current_line(), "error": self.error,
        }
