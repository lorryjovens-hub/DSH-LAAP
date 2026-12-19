"""Deterministic memory-retrieval scoring helpers (Recall@k / MRR).

Used by `scripts/memory_eval.py` against an offline copy of a state directory.
No model call: a query counts as hit when any expected substring appears in a
returned result's text within rank k.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, Iterable, List, Optional


def _texts(results: Any) -> List[str]:
    out: List[str] = []
    if not isinstance(results, list):
        return out
    for item in results:
        if isinstance(item, dict):
            out.append(str(item.get("text") or item.get("content") or ""))
        else:
            out.append(str(item))
    return out


def rerank_results(results: Any, query: str) -> List[Any]:
    """Lexical re-rank after merge: exact query phrase and explicit token coverage.

    The field/vault scores are not calibrated to each other; a strong exact
    token match (e.g. a repo name) should not be buried under generic words.
    """
    if not isinstance(results, list):
        return results
    cleaned = str(query or "").casefold().strip()
    tokens = [t for t in re.split(r"[\s，。,.!?！？；;、:：]+", cleaned) if len(t) >= 2]
    scored = []
    for item in results:
        text = str(item.get("text") or "").casefold() if isinstance(item, dict) else str(item).casefold()
        boost = 0.0
        if cleaned and cleaned in text:
            boost += 1.0
        if tokens:
            hits = sum(1 for token in tokens if token in text)
            boost += 0.6 * hits / len(tokens)
        base = float(item.get("score") or 0.0) if isinstance(item, dict) else 0.0
        scored.append((base + boost, item))
    scored.sort(key=lambda pair: -pair[0])
    return [item for _, item in scored]


def find_rank(results: Any, expected: Iterable[str], k: int = 5) -> int:
    """1-based rank of the first result containing any expected substring (0=miss)."""
    patterns = [str(x).casefold() for x in expected if str(x).strip()]
    if not patterns:
        return 0
    for index, text in enumerate(_texts(results)[: max(1, int(k))]):
        folded = text.casefold()
        if any(pattern in folded for pattern in patterns):
            return index + 1
    return 0


def evaluate_queries(recall_fn: Callable[[str], Any], qa: List[Dict[str, Any]],
                     k: int = 5) -> Dict[str, Any]:
    """Run recall_fn(query) for each QA row and aggregate Recall@k / MRR."""
    rows: List[Dict[str, Any]] = []
    hits = 0
    reciprocal = 0.0
    for item in qa:
        query = str(item.get("query") or "")
        expected = item.get("expected") or []
        if isinstance(expected, str):
            expected = [expected]
        results = recall_fn(query)
        rank = find_rank(results, expected, k=k)
        if rank:
            hits += 1
            reciprocal += 1.0 / rank
        rows.append({"query": query, "expected": expected, "rank": rank,
                     "hit": rank > 0, "top": _texts(results)[:k]})
    total = len(rows)
    return {
        "k": int(k), "n": total,
        "recall_at_k": round(hits / total, 4) if total else 0.0,
        "mrr": round(reciprocal / total, 4) if total else 0.0,
        "hits": hits, "rows": rows,
    }


def parse_qa_lines(lines: Iterable[str]) -> List[Dict[str, Any]]:
    import json
    qa: List[Dict[str, Any]] = []
    for raw in lines:
        text = str(raw or "").strip()
        if not text or text.startswith("#"):
            continue
        row = json.loads(text)
        if isinstance(row, dict) and row.get("query") and row.get("expected"):
            qa.append(row)
    return qa
