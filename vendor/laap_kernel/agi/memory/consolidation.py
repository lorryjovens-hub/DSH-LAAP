"""Memory consolidation: episodic bursts become semantic summaries.

Consolidation never discards the originals. It writes one *inferred* semantic
memory per group (same goal, same session), links it to its sources through
``causal_links``, marks the sources as consolidated and lowers their salience
so that recall surfaces the summary first and the episodes on demand.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

from laap_kernel.agi.common import clamp
from laap_kernel.agi.kernel.projections import LedgerOp

from .life_history import EvidenceGrade, LifeHistoryStore, MemoryItem, MemoryKind

__all__ = ["ConsolidationGroup", "ConsolidationPlan", "MemoryConsolidator"]

_NOISE = frozenset({"the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "with", "is", "was", "it"})


@dataclass
class ConsolidationGroup:
    key: str
    item_ids: List[str]
    start: float
    end: float


@dataclass
class ConsolidationPlan:
    groups: List[ConsolidationGroup] = field(default_factory=list)
    ops: List[LedgerOp] = field(default_factory=list)
    created: int = 0
    stats: Dict[str, Any] = field(default_factory=dict)

    def summary(self) -> Dict[str, Any]:
        return {"status": "ok" if self.created else "nothing_to_consolidate", "created": self.created, **self.stats}


class MemoryConsolidator:
    def __init__(self, min_group: int = 3, gap_s: float = 1800.0, max_items: int = 200, top_tokens: int = 12) -> None:
        self.min_group = max(int(min_group), 2)
        self.gap_s = max(float(gap_s), 0.0)  # a negative gap would mean "never the same session"
        self.max_items = max(int(max_items), 1)
        self.top_tokens = max(int(top_tokens), 1)

    def group(self, items: List[MemoryItem]) -> List[ConsolidationGroup]:
        """Group unconsolidated episodic items by goal and by session (gap > ``gap_s``)."""
        ordered = sorted(
            (item for item in items if item.kind == MemoryKind.EPISODIC and item.live and not item.consolidated),
            key=lambda item: item.created_at,
        )[-self.max_items :]
        groups: List[ConsolidationGroup] = []
        for item in ordered:
            key = item.goal_links[0] if item.goal_links else ""
            if groups:
                last = groups[-1]
                same_session = item.created_at - last.end <= self.gap_s and last.key == key
                if same_session:
                    last.item_ids.append(item.memory_id)
                    last.end = item.created_at
                    continue
            groups.append(ConsolidationGroup(key, [item.memory_id], item.created_at, item.created_at))
        return groups

    def plan(self, store: LifeHistoryStore, now: float = 0.0) -> ConsolidationPlan:
        """Build the ledger operations for one consolidation pass; commits nothing."""
        plan = ConsolidationPlan()
        groups = self.group(store.items)
        plan.groups = groups
        for group in groups:
            if len(group.item_ids) < self.min_group:
                continue
            items = [item for memory_id in group.item_ids if (item := store.get(memory_id)) is not None]
            content, stats = self._summarize(items, group)
            summary, op = store.stage(
                content,
                MemoryKind.SEMANTIC,
                evidence=EvidenceGrade.INFERRED,
                origin="consolidation",
                now=now,
                salience=0.7,
                importance=max(item.importance for item in items),
                confidence=clamp(0.5 + 0.05 * len(items)),
                goal_links=[group.key] if group.key else [],
                causal_links=group.item_ids,
            )
            plan.ops.append(op)
            plan.ops.extend(
                LedgerOp(
                    "memory",
                    "update",
                    item.memory_id,
                    {"consolidated": True, "salience": round(0.6 * item.salience, 6)},
                )
                for item in items
            )
            plan.created += 1
            plan.stats[summary.memory_id] = stats
        return plan

    def _summarize(self, items: List[MemoryItem], group: ConsolidationGroup) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        successes = [bool(item.content.get("success")) for item in items if "success" in item.content]
        errors = [float(item.content["prediction_error"]) for item in items if "prediction_error" in item.content]
        capabilities = Counter(
            str((item.content.get("action") or {}).get("capability"))
            for item in items
            if isinstance(item.content.get("action"), dict)
        )
        words = Counter(token for item in items for token in item.tokens if len(token) > 2 and token not in _NOISE)
        stats = {
            "episodes": len(items),
            "success_rate": round(sum(successes) / len(successes), 6) if successes else None,
            "mean_prediction_error": round(sum(errors) / len(errors), 6) if errors else None,
            "capabilities": dict(capabilities.most_common(5)),
            "span_s": round(group.end - group.start, 3),
        }
        subject = group.key or "session"
        text = f"{len(items)} episodes about {subject}"
        if successes:
            text += f"; success rate {stats['success_rate']:.0%}"
        if capabilities:
            text += "; mostly " + ", ".join(name for name, _ in capabilities.most_common(3))
        content = {
            "type": "consolidated_memory",
            "subject": subject,
            "text": text,
            "stats": stats,
            "frequent_tokens": [token for token, _ in words.most_common(self.top_tokens)],
            "sources": list(group.item_ids),
            "window": [group.start, group.end],
        }
        return content, stats
