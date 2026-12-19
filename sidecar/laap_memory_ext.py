"""记忆层补全 —— 工作记忆、巩固、遗忘、混合检索。

断层在哪：
  - 没有工作记忆：把「最近 3 条 episode」当语境，而不是「此刻在想的 7 件事」
  - 没有巩固：episode 永不上升为 semantic，抽象从不发生
  - 没有遗忘：只增不减，一年后检索全是噪音
  - 检索靠 difflib 整串相似度，中文上几乎只对「原句」有效

这一层全部是纯 stdlib，不改 vendored 引擎的数据结构（只读 trace 字段）。
"""

from __future__ import annotations

import math
import re
import time
from pathlib import Path
from collections import deque
from typing import Any, Dict, Iterable, List, Optional, Tuple

from laap_memory_quality import contains_junk_marker, is_junk_phrase
from laap_redact import redact_sensitive

# 中文虚词/高频无信息片段：巩固时不要把它们变成概念
STOP_TOKENS = {
    "用户", "我说", "的是", "这个", "那个", "一下", "什么", "怎么", "可以",
    "就是", "不是", "还是", "然后", "因为", "所以", "现在", "已经", "一个",
    "我们", "你们", "他们", "自己", "没有", "知道", "觉得", "时候", "问题",
    "用户说", "工具", "成功", "失败", "我做了",
}

WORKING_CAPACITY = 7


def tokens(text: str, limit: int = 12) -> List[str]:
    """中英混排的轻量分词：中文取 2-gram，英文按词。"""
    raw = str(text or "").lower()
    for mark in "，。？！、；：,.?!;:'\"()（）[]【】\n\t ":
        raw = raw.replace(mark, " ")
    out: List[str] = []
    for word in raw.split():
        if not word:
            continue
        if len(word) <= 2:
            out.append(word)
        else:
            out.append(word)
            out.extend(word[i : i + 2] for i in range(len(word) - 1))
    seen: List[str] = []
    for item in out:
        if item in STOP_TOKENS or len(item) < 2:
            continue
        if item not in seen:
            seen.append(item)
        if len(seen) >= limit:
            break
    return seen


CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_+#.-]{2,}")

# 额外的高频无信息短语（整段常见搭配），避免它们被当成"概念"
STOP_PHRASES = set(STOP_TOKENS) | {
    "用户说", "我做了", "这个", "那个", "什么", "怎么", "可以", "就是", "不是",
    "还是", "然后", "因为", "所以", "现在", "已经", "一个", "我们", "你们",
    "他们", "自己", "没有", "知道", "觉得", "时候", "问题", "工具", "成功",
    "失败", "今天", "明天", "昨天", "一些", "这样", "那样", "如果", "但是",
    "而且", "以及", "还有", "帮我", "帮我写", "告诉我", "看一下", "你觉得",
}


def frequent_phrases(
    texts: List[str],
    min_support: int = 3,
    min_len: int = 2,
    max_len: int = 12,
    limit: int = 24,
) -> List[Tuple[str, int]]:
    """找"最长频繁子串"（不是 2-gram 碎片）。

    做法：先统计 2..max_len 的所有 CJK 子串支持度，再按长度从长到短保留，
    被更长且支持度足够的串包含的短串丢弃。这样重复出现的专有名词
    （塔可夫斯基）会整体成概念，而不是被切成 塔可/可夫/斯基。
    英文按词保留，同样要求支持度。
    """
    support: Dict[str, int] = {}
    sample: Dict[str, str] = {}
    for text in texts:
        raw = str(text or "")
        for run in CJK_RUN_RE.findall(raw):
            upper = min(max_len, len(run))
            for length in range(min_len, upper + 1):
                for start in range(0, len(run) - length + 1):
                    piece = run[start : start + length]
                    support[piece] = support.get(piece, 0) + 1
                    if piece not in sample:
                        sample[piece] = raw[:80]
        for word in WORD_RE.findall(raw):
            key = word.lower()
            support[key] = support.get(key, 0) + 1
            if key not in sample:
                sample[key] = raw[:80]

    candidates = {
        piece: count
        for piece, count in support.items()
        if count >= min_support and piece.lower() not in STOP_PHRASES
    }
    kept: List[Tuple[str, int]] = []
    for piece in sorted(candidates, key=lambda x: (-len(x), -candidates[x])):
        if piece.lower() in STOP_PHRASES:
            continue
        if any(piece in longer and longer != piece for longer, _ in kept):
            continue
        kept.append((piece, candidates[piece]))
        if len(kept) >= limit:
            break
    return kept


class WorkingMemory:
    """此刻在心里的几件事（salience 排序，容量 7）。"""

    def __init__(self, state: Optional[List[Dict[str, Any]]] = None):
        self.items: deque = deque(maxlen=WORKING_CAPACITY)
        for item in state or []:
            try:
                self.items.append(
                    {
                        "content": redact_sensitive(item.get("content") or "")[:240],
                        "salience": float(item.get("salience") or 0.5),
                        "at": float(item.get("at") or time.time()),
                        "source": str(item.get("source") or ""),
                    }
                )
            except Exception:  # noqa: BLE001
                continue

    def add(self, content: str, salience: float = 0.5, source: str = "") -> None:
        text = redact_sensitive(str(content or "").strip())
        if not text:
            return
        existing = next((i for i in self.items if i["content"][:60] == text[:60]), None)
        if existing:
            existing["salience"] = min(1.0, float(existing["salience"]) + 0.1)
            existing["at"] = time.time()
            return
        self.items.append(
            {"content": text[:240], "salience": max(0.0, min(1.0, float(salience))), "at": time.time(), "source": source}
        )

    def top(self, limit: int = 4, half_life_min: float = 90.0) -> List[Dict[str, Any]]:
        now = time.time()
        scored = []
        for item in self.items:
            age_min = max(0.0, (now - float(item.get("at") or now)) / 60.0)
            freshness = 0.5 ** (age_min / max(1.0, half_life_min))
            scored.append((float(item.get("salience") or 0.5) * (0.5 + 0.5 * freshness), item))
        scored.sort(key=lambda pair: -pair[0])
        return [item for _, item in scored[:limit]]

    def to_list(self) -> List[Dict[str, Any]]:
        return [dict(i) for i in self.items]


class MemoryExt:
    """巩固 / 遗忘 / 混合检索。只读 vendored 对象，不改它们的类。"""

    def __init__(
        self,
        episodic: Any,
        semantic: Any,
        state: Optional[Dict[str, Any]] = None,
    ):
        self.episodic = episodic
        self.semantic = semantic
        state = state or {}
        self.last_consolidated: float = float(state.get("last_consolidated") or 0.0)
        self.last_forgotten: float = float(state.get("last_forgotten") or 0.0)
        self.consolidation_count: int = int(state.get("consolidation_count") or 0)
        self.forgotten_count: int = int(state.get("forgotten_count") or 0)
        self.auto_concepts: List[str] = list(state.get("auto_concepts") or [])
        self.on_write = None  # optional callback(kind, text) for provenance/auditing

    # ── 巩固：episode → semantic ─────────────────────────────────────
    def consolidate(self, now: Optional[float] = None, window: int = 120, min_support: int = 3) -> Dict[str, Any]:
        now = now or time.time()
        episodes = list(getattr(self.episodic, "episodes", []))[-window:]
        contents: List[str] = []
        for trace in episodes:
            try:
                content = str(getattr(trace, "content", "") or "")
                if content and not contains_junk_marker(content):
                    contents.append(content)
            except Exception:  # noqa: BLE001
                continue
        # G3：用「最长频繁子串」代替 2-gram 碎片，专有名词不再被切碎
        phrases = [(phrase, count) for phrase, count in frequent_phrases(
            contents, min_support=min_support, limit=24) if not is_junk_phrase(phrase)]

        added_concepts = 0
        added_facts = 0
        try:
            concepts = getattr(self.semantic, "concepts", {})
        except Exception:  # noqa: BLE001
            concepts = {}

        for phrase, count in phrases:
            if phrase in concepts:
                continue
            try:
                self.semantic.encode_concept(
                    phrase,
                    f"反复出现于 {count} 段经历（最长频繁子串），例如：{contents[0][:60]}"
                    if contents
                    else f"反复出现 {count} 次",
                    category="auto",
                    attributes={"support": count, "learned_at": now, "source": "frequent_phrase"},
                )
                added_concepts += 1
                self.auto_concepts.append(phrase)
                if callable(getattr(self, "on_write", None)):
                    try:
                        self.on_write("concept", f"{phrase}：反复出现于 {count} 段经历")
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001
                continue

        # 用户偏好型事实：从「用户说：…喜欢/讨厌/习惯…」里抽一条
        for sample in samples_of(episodes, ("喜欢", "讨厌", "偏好", "习惯", "总是")):
            try:
                body = sample.split("：", 1)[-1]
                body = str(body or "").strip()
                if not body or contains_junk_marker(body):
                    continue
                self.semantic.encode_fact("用户", "提到", body[:120], confidence=0.6)
                added_facts += 1
                if callable(getattr(self, "on_write", None)):
                    try:
                        self.on_write("fact", f"用户 提到 {body[:120]}")
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001
                break
            if added_facts >= 5:
                break

        self.last_consolidated = now
        self.consolidation_count += 1
        self.auto_concepts = self.auto_concepts[-200:]
        return {
            "ok": True,
            "concepts_added": added_concepts,
            "facts_added": added_facts,
            "window": len(episodes),
            "total_concepts": len(concepts) + added_concepts,
        }

    # ── 遗忘 ─────────────────────────────────────────────────────────
    def forget(self, now: Optional[float] = None, max_prune: int = 40) -> Dict[str, Any]:
        """按强度衰减 + 剪枝。重要的不动，琐碎的自然淡掉。"""
        now = now or time.time()
        pruned = 0
        before = 0
        kept = []
        try:
            episodes = list(getattr(self.episodic, "episodes", []))
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "episodic unavailable"}
        before = len(episodes)
        for trace in episodes:
            try:
                age_h = max(0.0, (now - float(getattr(trace, "timestamp", now))) / 3600.0)
                priority = str(getattr(getattr(trace, "priority", None), "value", getattr(trace, "priority", "")))
                important = priority.lower() in ("core", "important")
                confidence = float(getattr(trace, "confidence", 0.5) or 0.5)
                if age_h > 1.0:
                    decayed = confidence * math.exp(-0.01 * age_h)
                    trace.confidence = max(0.15 if important else 0.01, decayed)
                strength = float(getattr(trace, "strength", 0.5) or 0.5)
                if not important and age_h > 24 and strength < 0.06 and pruned < max_prune:
                    pruned += 1
                    continue
                kept.append(trace)
            except Exception:  # noqa: BLE001
                kept.append(trace)
        try:
            self.episodic.episodes = kept
        except Exception:  # noqa: BLE001
            pass
        self.last_forgotten = now
        self.forgotten_count += pruned
        return {"ok": True, "pruned": pruned, "kept": len(kept), "before": before}

    # ── 混合检索 ─────────────────────────────────────────────────────
    def score(self, trace: Any, query_tokens: Iterable[str], now: Optional[float] = None) -> float:
        now = now or time.time()
        try:
            content = str(getattr(trace, "content", "") or "")
        except Exception:  # noqa: BLE001
            return 0.0
        qset = set(query_tokens or [])
        cset = set(tokens(content, limit=20))
        overlap = len(qset & cset) / max(1, len(qset))
        age_h = max(0.0, (now - float(getattr(trace, "timestamp", now))) / 3600.0)
        recency = 0.5 ** (age_h / 72.0)
        try:
            salience = min(1.0, abs(float(getattr(trace, "emotional_valence", 0.0))) + float(getattr(trace, "emotional_arousal", 0.0)))
        except Exception:  # noqa: BLE001
            salience = 0.0
        strength = float(getattr(trace, "strength", 0.5) or 0.5)
        return 0.55 * overlap + 0.18 * recency + 0.12 * salience + 0.15 * strength

    def recall(
        self,
        query: str,
        limit: int = 5,
        now: Optional[float] = None,
        min_score: float = 0.08,
    ) -> List[Tuple[float, Any]]:
        now = now or time.time()
        qt = tokens(query, limit=10)
        if not qt:
            return []
        scored: List[Tuple[float, Any]] = []
        for trace in list(getattr(self.episodic, "episodes", [])):
            try:
                s = self.score(trace, qt, now)
            except Exception:  # noqa: BLE001
                continue
            if s >= min_score:
                scored.append((s, trace))
        scored.sort(key=lambda pair: -pair[0])
        for score, trace in scored[:limit]:
            try:
                trace.access()  # 复述会强化记忆
            except Exception:  # noqa: BLE001
                pass
        return scored[:limit]

    def context_line(self, wm: Optional[WorkingMemory] = None) -> str:
        items = (wm or WorkingMemory()).top(limit=4)
        if not items:
            return ""
        return "；".join(str(i["content"])[:80] for i in items)

    def stats(self) -> Dict[str, Any]:
        return {
            "consolidation_count": self.consolidation_count,
            "forgotten_count": self.forgotten_count,
            "auto_concepts": len(self.auto_concepts),
            "last_consolidated": self.last_consolidated,
            "last_forgotten": self.last_forgotten,
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "last_consolidated": self.last_consolidated,
            "last_forgotten": self.last_forgotten,
            "consolidation_count": self.consolidation_count,
            "forgotten_count": self.forgotten_count,
            "auto_concepts": self.auto_concepts[-200:],
        }


def samples_of(episodes: List[Any], markers: Tuple[str, ...]) -> List[str]:
    out: List[str] = []
    for trace in episodes:
        try:
            content = str(getattr(trace, "content", "") or "")
        except Exception:  # noqa: BLE001
            continue
        if "用户说" in content and any(m in content for m in markers):
            out.append(content)
    return out


class SemanticIndex:
    """语义检索（laap_semantic_memory，无向量依赖时自动降级 TF-IDF）。

    它是双写的一方：episode 仍由 memory_system 管，语义索引只负责「按意思找」。
    路径显式传，不落进 laap-AGI 源码树。
    """

    def __init__(self, memory: Optional[Any], path: Optional[Path] = None):
        self.memory = memory
        self.path = Path(path) if path else None
        self.added = 0
        self.error = "" if memory else "semantic memory unavailable"

    def add(self, text: str, meta: Optional[Dict[str, Any]] = None) -> bool:
        if not self.memory or not text:
            return False
        try:
            self.memory.add(str(text)[:1200], meta or {})
            self.added += 1
            return True
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return False

    def recall(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        if not self.memory or not query:
            return []
        try:
            results = self.memory.recall(str(query), top_k=top_k) or []
        except Exception as exc:  # noqa: BLE001
            self.error = repr(exc)
            return []
        out: List[Dict[str, Any]] = []
        for item in results:
            if isinstance(item, dict):
                text = item.get("text") or item.get("content") or ""
                score = item.get("score") or item.get("similarity") or 0.0
            else:
                text, score = str(item)[:300], 0.0
            if text:
                out.append({"kind": "semantic-index", "text": str(text)[:300], "score": round(float(score or 0), 3)})
        return out

    def stats(self) -> Dict[str, Any]:
        return {"available": bool(self.memory), "added": self.added, "error": self.error}
