#!/usr/bin/env python3
"""Retrieval-eval metric helpers and QA set sanity."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_memory_eval import evaluate_queries, find_rank, parse_qa_lines, rerank_results  # noqa: E402


def test_metrics_and_qa_set():
    results = [
        {"kind": "episodic", "text": "用户说：大肥鱼能刷 B站"},
        {"kind": "vault", "text": "动态涌现架构"},
        {"kind": "field", "text": "RAG 不是记忆的本质"},
    ]
    assert find_rank(results, ["B站"], k=5) == 1
    assert find_rank(results, ["动态", "涌现"], k=5) == 2
    assert find_rank(results, ["不存在的词"], k=5) == 0
    assert find_rank(results, ["RAG"], k=2) == 0
    reranked = rerank_results([
        {"text": "我在写代码", "score": 0.9},
        {"text": "用户说：拉取 LAAP-Nexus-JEPA 代码", "score": 0.7},
    ], "LAAP-Nexus-JEPA 代码")
    assert "LAAP-Nexus-JEPA" in reranked[0]["text"], reranked
    report = evaluate_queries(
        lambda query: results if "大肥鱼" in query else [],
        [{"query": "大肥鱼 B站", "expected": ["B站"]},
         {"query": "别的问题", "expected": ["动态"]}], k=5)
    assert report["n"] == 2 and report["hits"] == 1
    assert report["recall_at_k"] == 0.5 and report["mrr"] == 0.5
    qa_path = HERE.parent / "scripts" / "memory_eval_qa.jsonl"
    qa = parse_qa_lines(qa_path.read_text(encoding="utf-8").splitlines())
    assert len(qa) >= 10, len(qa)
    assert all(row.get("query") and row.get("expected") for row in qa)
    # each line must be valid JSON and have unique queries
    assert len({row["query"] for row in qa}) == len(qa)


def main():
    test_metrics_and_qa_set()
    print("test_memory_eval PASS")


if __name__ == "__main__":
    main()
