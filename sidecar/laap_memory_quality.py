"""Memory hygiene: junk filters, compact lexical index, unified recall ranking.

The sidecar had accumulated junk semantic concepts (self-referential
"Concept related to ..." chains and frequency-mined boilerplate), a 7.7 MB
semantic index dominated by 20k-dimension hashed embeddings, and recall scores
that mixed incomparable scales. This module provides the small, auditable
pieces used by the sidecar and by the offline memory maintenance CLI:

* ``is_junk_phrase`` / ``is_junk_concept`` — deterministic filters at write
  time and for cleanup;
* ``LexicalMemoryIndex`` — a compact, deduplicating, keyword index (no
  per-entry huge embeddings; migrates the legacy index format on load);
* ``merge_recall`` — deduplicated cross-store ranking by relative relevance,
  source trust, provenance and recency;
* ``cleanup_*`` — inspect/clean persisted state in place or offline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from laap_redact import redact_sensitive

HARD_JUNK_MARKERS = ("concept related to", "反复出现于", "最长频繁子串")

# Function words / generic fragments that carried no memory value when mined
# from n-grams. Kept intentionally conservative: domain nouns are not listed.
STOP_PHRASES = {
    "的", "了", "是", "我", "你", "他", "她", "它", "我们", "你们", "他们", "这", "那",
    "这个", "那个", "什么", "怎么", "为什么", "可以", "可能", "一下", "一个", "没有",
    "就是", "还是", "然后", "因为", "所以", "如果", "但是", "而且", "已经", "现在",
    "用户", "用户说", "户说", "我说", "你说", "事实", "继续", "开始", "开始做", "帮我", "的梯",
    "不要", "不是", "是不是", "可以发", "可以刷", "怎么用", "是什么", "怎么样",
    "related_to", "concept", "user", "assistant", "system", "true", "false",
    "the", "and", "for", "with", "that", "this", "from", "you", "are", "was",
}

SHORT_ASCII_ALLOW = {
    "laap", "dsh", "mcp", "qq", "adb", "api", "app", "pdf", "cpu", "gpu", "ios",
    "llm", "json", "jepa", "http", "url", "web", "cli", "sdk", "sql", "git",
}

_CJK = re.compile(r"[\u4e00-\u9fff]")


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def contains_junk_marker(text: Any) -> bool:
    """Hard marker test for generated/semantic-junk memories (no length limit)."""
    low = _norm(text).lower()
    if not low:
        return False
    if any(marker in low for marker in HARD_JUNK_MARKERS):
        return True
    return low.count("related_to") >= 3


def is_junk_phrase(text: Any) -> bool:
    """True for fragments/boilerplate that must not become a concept or token."""
    s = _norm(text)
    if not s:
        return True
    low = s.lower()
    if any(marker in low for marker in HARD_JUNK_MARKERS):
        return True
    if len(s) > 80 or "\n" in s:
        return True
    if low in STOP_PHRASES:
        return True
    if _CJK.search(s):
        if len(s) < 2:
            return True
        return not bool(re.search(r"[\u4e00-\u9fffA-Za-z0-9]", s))
    if re.fullmatch(r"[a-z0-9_.-]+", low):
        if len(low) < 2 or low in STOP_PHRASES:
            return True
        if len(low) <= 3 and low not in SHORT_ASCII_ALLOW:
            return True
        if low.startswith(("-", "_", ".")) or low.endswith(("-", "_", ".")):
            return True
        if ".." in low or "--" in low:
            return True
        if not re.search(r"[aeiou]", low) and low not in SHORT_ASCII_ALLOW:
            return True
        return False
    return len(re.findall(r"[A-Za-z0-9\u4e00-\u9fff]", s)) < 2


def is_junk_concept(concept_id: Any, definition: Any = "") -> bool:
    """True for semantic concepts created by self-referential/boilerplate noise."""
    cid = _norm(concept_id)
    definition = _norm(definition)
    if not cid:
        return True
    low_cid = cid.lower()
    if "concept related to" in low_cid or "反复出现于" in cid or "最长频繁子串" in cid:
        return True
    if len(cid) > 80 or "\n" in cid:
        return True
    if not _CJK.search(cid) and is_junk_phrase(cid):
        # ASCII-only concept IDs still get fragment checks; CJK concepts such as
        # "用户" are legitimate fact endpoints and are not rejected as stop words.
        return True
    if cid in STOP_PHRASES and cid != "用户":
        return True
    if "反复出现于" in definition or "最长频繁子串" in definition:
        return True
    if len(definition) > 240:
        return True
    if definition.lower().count("concept related to") >= 2:
        return True
    return False


def tokenize(text: Any) -> List[str]:
    """Language-light tokens: CJK bigrams + lowercase ASCII alphanumeric words."""
    s = str(text or "").lower()
    out: List[str] = []
    for run in re.findall(r"[\u4e00-\u9fff]+", s):
        if len(run) == 1:
            out.append(run)
        else:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
    out.extend(re.findall(r"[a-z0-9_]{2,}", s))
    return out


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


class LexicalMemoryIndex:
    """Compact, deduplicating keyword index stored as one small JSON file.

    Legacy ``LaapSemanticMemory`` files (each entry with a huge embedding list)
    are migrated on load: embeddings are dropped, duplicate/junk texts removed,
    and the file is rewritten in the small ``laap.lexical.v1`` format.
    """

    SCHEMA = "laap.lexical.v1"
    MAX_ENTRIES = 2000

    def __init__(self, path: Path, *, migrate: bool = True):
        self.path = Path(path)
        self.memories: List[Dict[str, Any]] = []
        self.added = 0
        self.error = ""
        self.migrated = False
        self.legacy_entries = 0
        self.removed = 0
        self._dirty = False
        self._load(migrate=migrate)

    # ── 持久化 ─────────────────────────────────────────────────────────
    def _load(self, migrate: bool) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return
        raw = data.get("memories") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            self.error = "unsupported semantic index format"
            return
        self.legacy_entries = len(raw)
        legacy_format = not (isinstance(data, dict) and data.get("schema") == self.SCHEMA)
        seen = set()
        kept: List[Dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                self.removed += 1
                continue
            if "embedding" in item:
                legacy_format = True
            self.migrated = self.migrated or "embedding" in item
            text = _norm(item.get("text") or item.get("content") or "")[:1200]
            if not text or contains_junk_marker(text):
                self.removed += 1
                continue
            key = text_hash(text)
            if key in seen:
                self.removed += 1
                continue
            seen.add(key)
            entry: Dict[str, Any] = {"text": text, "ts": _coerce_ts(item.get("ts") or item.get("timestamp")),
                                     "meta": item.get("meta") if isinstance(item.get("meta"), dict) else {}}
            kept.append(entry)
        kept = kept[-self.MAX_ENTRIES:]
        self.memories = kept
        if migrate and (legacy_format or self.migrated or len(kept) != len(raw)):
            self._dirty = True
            self._save()

    def _save(self) -> None:
        payload = {"schema": self.SCHEMA, "updated": round(time.time(), 3), "memories": self.memories}
        try:
            _atomic_write_text(self.path, json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
            self._dirty = False
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)

    # ── 写 ─────────────────────────────────────────────────────────────
    def add(self, text: str, meta: Optional[Dict[str, Any]] = None) -> bool:
        s = _norm(text)[:1200]
        if not s or contains_junk_marker(s):
            return False
        key = text_hash(s)
        if any(text_hash(item.get("text") or "") == key for item in self.memories):
            return False
        self.memories.append({"text": s, "ts": round(time.time(), 3),
                              "meta": dict(meta or {})})
        if len(self.memories) > self.MAX_ENTRIES:
            self.memories = self.memories[-self.MAX_ENTRIES:]
        self.added += 1
        self._dirty = True
        self._save()
        return True

    # ── 读 ─────────────────────────────────────────────────────────────
    def recall(self, query: str, top_k: int = 5, min_score: float = 0.0) -> List[Dict[str, Any]]:
        query = str(query or "").strip()
        if not query or not self.memories:
            return []
        q_tokens = set(tokenize(query))
        if not q_tokens:
            return []
        now = time.time()
        scored: List[Tuple[float, Dict[str, Any]]] = []
        for item in self.memories:
            text = str(item.get("text") or "")
            d_tokens = set(tokenize(text))
            if not d_tokens:
                continue
            overlap = len(q_tokens & d_tokens)
            if not overlap:
                continue
            relevance = overlap / max(1, len(q_tokens))
            precision = overlap / max(1, len(d_tokens))
            ts = float(item.get("ts") or 0.0)
            recency = 0.5 if not ts else 0.5 ** (max(0.0, now - ts) / 3600.0 / (24 * 30))
            score = 0.78 * relevance + 0.12 * precision + 0.10 * recency
            if score >= min_score:
                scored.append((score, item))
        scored.sort(key=lambda pair: -pair[0])
        return [
            {"kind": "semantic-index", "text": str(item.get("text") or "")[:400],
             "score": round(score, 4), "ts": item.get("ts")}
            for score, item in scored[:max(1, min(20, int(top_k or 5)))]
        ]

    def stats(self) -> Dict[str, Any]:
        size = 0
        try:
            size = self.path.stat().st_size if self.path.exists() else 0
        except Exception:  # noqa: BLE001
            pass
        return {"available": True, "added": self.added, "entries": len(self.memories),
                "bytes": size, "schema": self.SCHEMA, "migrated": self.migrated,
                "legacy_entries": self.legacy_entries, "removed": self.removed,
                "error": self.error}


def text_hash(text: Any) -> str:
    return hashlib.sha256(_norm(text).encode("utf-8")).hexdigest()[:16]


def _coerce_ts(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return time.time()
    try:
        from datetime import datetime

        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except Exception:  # noqa: BLE001
        return time.time()


# ── recall ranking ──────────────────────────────────────────────────────
KIND_TRUST = {"episodic": 0.72, "semantic": 0.62, "procedural": 0.70,
              "vault": 0.78, "semantic-index": 0.50, "field": 0.85}
SOURCE_TRUST = {"tool_verified": 0.9, "external_verified": 0.9,
                "user_said": 0.65, "self_inferred": 0.35}


def merge_recall(groups: Iterable[Tuple[str, List[Dict[str, Any]]]], *,
                 query: str = "", now: Optional[float] = None,
                 limit: int = 8) -> List[Dict[str, Any]]:
    """Rank heterogeneous results by relative relevance + trust + recency; dedupe."""
    now = now or time.time()
    best: Dict[str, Dict[str, Any]] = {}
    for kind, items in groups:
        clean = [item for item in (items or [])
                 if isinstance(item, dict) and _norm(item.get("text"))]
        clean = [item for item in clean if not contains_junk_marker(item.get("text"))]
        if not clean:
            continue
        scores: List[float] = []
        for item in clean:
            try:
                scores.append(max(0.0, float(item.get("score") or 0.0)))
            except (TypeError, ValueError):
                scores.append(0.0)
        max_score = max(scores) or 1.0
        for index, (item, raw) in enumerate(zip(clean, scores)):
            text = redact_sensitive(_norm(item.get("text")))
            normalized = re.sub(r"\s+", " ", text.lower())[:220]
            key = hashlib.sha1(normalized.encode("utf-8")).hexdigest()
            raw_rel = raw / max_score if max_score > 0 else 0.0
            rank_rel = (len(clean) - index) / max(1, len(clean))
            relevance = 0.5 * raw_rel + 0.5 * rank_rel
            trust = KIND_TRUST.get(kind, 0.5)
            source = str(item.get("source") or "")
            verified = bool(item.get("verified")) or source in ("tool_verified", "external_verified")
            source_weight = SOURCE_TRUST.get(source, 0.35)
            ts = item.get("ts")
            recency = 0.5
            if isinstance(ts, (int, float)) and ts > 0:
                recency = 0.5 ** (max(0.0, now - float(ts)) / 3600.0 / (24 * 30))
            score = 0.60 * relevance + 0.22 * trust + 0.10 * source_weight + 0.08 * recency
            if verified:
                score += 0.04
            candidate = {
                "kind": item.get("kind") or kind,
                "text": text[:500],
                "score": round(min(1.5, score), 4),
                "source": source,
                "verified": verified,
            }
            if item.get("at"):
                candidate["at"] = item.get("at")
            previous = best.get(key)
            if previous is None or candidate["score"] > previous["score"]:
                best[key] = candidate
    results = sorted(best.values(), key=lambda item: (-item["score"], len(item["text"])))
    return results[:max(1, min(20, int(limit or 8)))]


# ── cleanup ─────────────────────────────────────────────────────────────
def cleanup_state_dict(state: Dict[str, Any]) -> Dict[str, Any]:
    """Clean persisted lifeform payload in place; returns a report."""
    report: Dict[str, Any] = {
        "facts_removed": 0, "facts_before": 0, "facts_after": 0,
        "auto_concepts_removed": 0, "auto_concepts_before": 0, "auto_concepts_after": 0,
        "episodic_duplicates_removed": 0, "skills_duplicates_removed": 0,
        "samples": [],
    }
    memory = state.get("memory")
    if isinstance(memory, dict):
        facts = memory.get("facts")
        if isinstance(facts, list):
            report["facts_before"] = len(facts)
            kept = []
            seen = set()
            for item in facts:
                if not isinstance(item, dict):
                    report["facts_removed"] += 1
                    continue
                subject = str(item.get("subject") or "")
                definition = str(item.get("object") or "")
                if is_junk_concept(subject, definition):
                    report["facts_removed"] += 1
                    if len(report["samples"]) < 5:
                        report["samples"].append({"kind": "fact", "text":
                                                  f"{subject[:40]} -> {definition[:60]}"})
                    continue
                key = (subject, str(item.get("predicate") or ""), definition[:200])
                if key in seen:
                    report["facts_removed"] += 1
                    continue
                seen.add(key)
                kept.append(item)
            memory["facts"] = kept
            report["facts_after"] = len(kept)
        episodic = memory.get("episodic")
        if isinstance(episodic, list):
            seen = set()
            kept = []
            for item in episodic:
                if not isinstance(item, dict):
                    continue
                text = _norm(item.get("content"))
                if not text:
                    continue
                key = text_hash(text)
                if key in seen:
                    report["episodic_duplicates_removed"] += 1
                    continue
                seen.add(key)
                kept.append(item)
            if len(kept) != len(episodic):
                memory["episodic"] = kept
        skills = memory.get("skills")
        if isinstance(skills, list):
            seen = set()
            kept = []
            for item in skills:
                if not isinstance(item, dict):
                    continue
                key = (str(item.get("id") or ""), str(item.get("name") or ""),
                       tuple(str(s) for s in (item.get("steps") or [])))
                if key in seen:
                    report["skills_duplicates_removed"] += 1
                    continue
                seen.add(key)
                kept.append(item)
            if len(kept) != len(skills):
                memory["skills"] = kept
    mext = state.get("memory_ext")
    if not isinstance(mext, dict):
        mext = state.get("memory_maintenance")
    if isinstance(mext, dict) and isinstance(mext.get("auto_concepts"), list):
        auto = mext["auto_concepts"]
        report["auto_concepts_before"] = len(auto)
        seen = set()
        kept = []
        for token in auto:
            text = _norm(token)
            if not text or text in seen or is_junk_phrase(text):
                report["auto_concepts_removed"] += 1
                if len(report["samples"]) < 8 and text:
                    report["samples"].append({"kind": "auto_concept", "text": text[:40]})
                continue
            seen.add(text)
            kept.append(text)
        mext["auto_concepts"] = kept
        report["auto_concepts_after"] = len(kept)
    return report


def _compact_index_data(data: Any) -> Tuple[List[Dict[str, Any]], int]:
    raw = data.get("memories") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        return [], 0
    kept: List[Dict[str, Any]] = []
    seen = set()
    removed = 0
    for item in raw:
        if not isinstance(item, dict):
            removed += 1
            continue
        text = _norm(item.get("text") or item.get("content") or "")[:1200]
        if not text or contains_junk_marker(text):
            removed += 1
            continue
        key = text_hash(text)
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        kept.append({"text": text, "ts": _coerce_ts(item.get("ts") or item.get("timestamp")),
                     "meta": item.get("meta") if isinstance(item.get("meta"), dict) else {}})
    return kept, removed


def cleanup_state_dir(state_dir: str | Path, *, apply: bool = False) -> Dict[str, Any]:
    """Inspect (default) or apply cleanup to lifeform.json + semantic_index.json."""
    base = Path(state_dir).expanduser().resolve()
    report: Dict[str, Any] = {"state_dir": str(base), "apply": bool(apply),
                              "files": {}, "changed": False, "backup_dir": ""}
    life_path = base / "lifeform.json"
    index_path = base / "semantic_index.json"
    life_data = None
    life_report: Dict[str, Any] = {}
    if life_path.exists():
        try:
            data = json.loads(life_path.read_text(encoding="utf-8"))
            life_report = cleanup_state_dict(data)
            if any(life_report.get(key) for key in (
                    "facts_removed", "auto_concepts_removed",
                    "episodic_duplicates_removed", "skills_duplicates_removed")):
                life_data = data
        except Exception as exc:  # noqa: BLE001
            life_report = {"error": repr(exc)}
            report["files"]["lifeform"] = life_report
    if life_report:
        report["files"]["lifeform"] = life_report
    index_clean = None
    index_report: Dict[str, Any] = {}
    if index_path.exists():
        before_bytes = index_path.stat().st_size
        try:
            raw_data = json.loads(index_path.read_text(encoding="utf-8"))
            cleaned, removed = _compact_index_data(raw_data)
            compact = {"schema": LexicalMemoryIndex.SCHEMA, "updated": round(time.time(), 3),
                       "memories": cleaned}
            encoded = json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
            raw_entries = raw_data.get("memories") or []
            schema_ok = isinstance(raw_data, dict) and raw_data.get("schema") == LexicalMemoryIndex.SCHEMA
            legacy_layout = any(
                (not isinstance(item, dict) or "embedding" in item
                 or bool(set(item) - {"text", "ts", "meta"})
                 or not isinstance(item.get("ts"), (int, float)))
                for item in raw_entries
            )
            index_report = {"entries_before": len(raw_entries),
                            "entries_after": len(cleaned), "removed": removed,
                            "bytes_before": before_bytes, "bytes_after": len(encoded.encode("utf-8")),
                            "legacy_embeddings": any(
                                isinstance(i, dict) and "embedding" in i
                                for i in raw_entries),
                            "changed": bool(removed or legacy_layout or not schema_ok)}
            if index_report["changed"]:
                index_clean = encoded
        except Exception as exc:  # noqa: BLE001
            index_report = {"error": repr(exc)}
        report["files"]["semantic_index"] = index_report
    report["changed"] = bool(life_data is not None or index_clean is not None)
    if apply and report["changed"]:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = base / "backups" / f"memory-{stamp}"
        backup.mkdir(parents=True, exist_ok=True)
        if life_data is not None and life_path.exists():
            shutil.copy2(life_path, backup / "lifeform.json")
            _atomic_write_text(life_path, json.dumps(life_data, ensure_ascii=False))
        if index_clean is not None and index_path.exists():
            shutil.copy2(index_path, backup / "semantic_index.json")
            _atomic_write_text(index_path, index_clean)
        report["backup_dir"] = str(backup)
    return report


def cleanup_engines(semantic: Any = None, mem_ext: Any = None, episodic: Any = None) -> Dict[str, Any]:
    """Clean restored in-memory memory containers at sidecar startup."""
    report: Dict[str, Any] = {"concepts_removed": 0, "auto_concepts_removed": 0,
                              "episodic_duplicates_removed": 0}
    concepts = getattr(semantic, "concepts", None) if semantic is not None else None
    if isinstance(concepts, dict):
        removed = []
        for concept_id, concept in list(concepts.items()):
            definition = ""
            if isinstance(concept, dict):
                definition = str(concept.get("definition") or "")
            else:
                definition = str(concept or "")
            if is_junk_concept(concept_id, definition):
                removed.append(concept_id)
        for concept_id in removed:
            concepts.pop(concept_id, None)
        relations = getattr(semantic, "relations", None) if semantic is not None else None
        if isinstance(relations, dict) and removed:
            removed_set = set(removed)
            for key in removed:
                relations.pop(key, None)
            for key, edges in list(relations.items()):
                if isinstance(edges, list):
                    relations[key] = [
                        edge for edge in edges
                        if not (isinstance(edge, (tuple, list)) and edge
                                and edge[0] in removed_set)
                    ]
        report["concepts_removed"] = len(removed)
    auto = getattr(mem_ext, "auto_concepts", None) if mem_ext is not None else None
    if isinstance(auto, list):
        before = len(auto)
        kept = []
        seen = set()
        for token in auto:
            text = _norm(token)
            if not text or text in seen or is_junk_phrase(text):
                continue
            seen.add(text)
            kept.append(text)
        if mem_ext is not None:
            mem_ext.auto_concepts = kept
        report["auto_concepts_removed"] = before - len(kept)
    episodes = getattr(episodic, "episodes", None) if episodic is not None else None
    if isinstance(episodes, list):
        seen = set()
        kept = []
        for trace in episodes:
            content = _norm(getattr(trace, "content", ""))
            if not content:
                continue
            key = text_hash(content)
            if key in seen:
                continue
            seen.add(key)
            kept.append(trace)
        removed = len(episodes) - len(kept)
        if removed and episodic is not None:
            episodic.episodes = kept
        report["episodic_duplicates_removed"] = removed
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", default=str(Path.home() / ".laap"))
    parser.add_argument("--apply", action="store_true",
                        help="write cleaned state (backup is created first); default is dry-run")
    parser.add_argument("--report", default="")
    args = parser.parse_args(argv)
    result = cleanup_state_dir(args.state_dir, apply=args.apply)
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        _atomic_write_text(Path(args.report), encoded)
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
