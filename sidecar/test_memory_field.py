#!/usr/bin/env python3
"""Memory Field v1: gate, spreading activation, need bias, reconsolidation, metamemory."""
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_memory_field import MemoryField  # noqa: E402


def make_field(root):
    return MemoryField(root / "memory_field.json")


def test_encoding_gate():
    assert MemoryField.encoding_gate(surprise=0.1, need_relevance=0.1, affect=0.2)["store"] is False
    high = MemoryField.encoding_gate(surprise=0.8, need_relevance=0.9, affect=0.8,
                                     verified=True, commitment=True)
    assert high["store"] is True and high["score"] >= 0.42, high
    boundary = MemoryField.encoding_gate(surprise=0.5, need_relevance=0.5, affect=0.5)
    assert 0 < boundary["score"] < 1 and set(boundary["components"]) == {
        "surprise", "need", "affect", "verified", "commitment"}


def test_spreading_activation_associates_without_query_overlap():
    root = Path(tempfile.mkdtemp(prefix="laap-field-"))
    try:
        field = make_field(root)
        now = time.time()
        a = field.encode("episode", "周报模板文件路径在项目A", source="user_said",
                         ts=now, strength=0.9, needs={"growth": 0.6})
        b = field.encode("episode", "项目A周报模板文件说明", source="user_said",
                         ts=now, strength=0.7)
        c = field.encode("episode", "用户喜欢猫", source="self_inferred", ts=now)
        assert a and b and c
        # B 与查询「路径」没有共同 token；它只能通过 A 的联想边被激活。
        out = field.activate("路径", limit=5)
        texts = [item["text"] for item in out["results"]]
        assert texts[0] == a["text"], texts
        assert b["text"] in texts, texts
        assert c["text"] not in texts, texts
        assert out["active_ids"]
        b_item = [item for item in out["results"] if item["text"] == b["text"]][0]
        assert b_item["activation"] > 0.03, b_item
        assert "seeds" in out and len(out["seeds"]) == 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_need_biased_activation_and_metamemory():
    root = Path(tempfile.mkdtemp(prefix="laap-field-need-"))
    try:
        field = make_field(root)
        now = time.time()
        autonomy = field.encode("episode", "自己决定项目方向", ts=now, strength=0.8,
                                needs={"autonomy": 1.0}, verified=True)
        related = field.encode("episode", "一起决定课程安排", ts=now, strength=0.8,
                               needs={"relatedness": 1.0}, verified=True)
        assert autonomy and related
        out = field.activate("决定", need_weights={"autonomy": 1.0, "relatedness": 0.0}, limit=5)
        assert out["results"], out
        assert out["results"][0]["text"] == autonomy["text"], out["results"]
        assert out["results"][0]["score"] > [
            item for item in out["results"] if item["text"] == related["text"]
        ][0]["score"]
        # 元记忆：高覆盖 + 已核验 → 置信足够；完全不匹配 → 明确不确定。
        confident = field.activate("自己决定项目方向", limit=5)
        assert confident["confidence"] >= 0.45 and confident["uncertain"] is False, confident
        empty = field.activate("zzzz-不存在的记忆-qqqq", limit=5)
        assert empty["results"] == [] and empty["uncertain"] is True and empty["confidence"] == 0.0
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_reconsolidation_and_persistence():
    root = Path(tempfile.mkdtemp(prefix="laap-field-consol-"))
    try:
        field = make_field(root)
        now = time.time()
        first = field.encode("episode", "周报模板文件路径在项目A", ts=now, strength=0.6)
        second = field.encode("episode", "项目A周报模板文件说明", ts=now, strength=0.6)
        before = float(first["strength"])
        out = field.activate("路径", limit=5)
        assert out["active_ids"]
        result = field.reinforce(out["active_ids"], "路径")
        assert result["reinforced"] >= 1
        assert first["recall_count"] >= 1 and first["reconstruction_count"] >= 1
        assert float(first["strength"]) > before
        assert field.recall_count == 1
        reloaded = MemoryField(root / "memory_field.json")
        assert reloaded.nodes[first["id"]]["recall_count"] == 1
        assert reloaded.nodes[second["id"]]["recall_count"] == 1
        assert reloaded.recall_count == 1
        assert reloaded.edges, "co-recall/reconsolidation edges missing"
        # 重复编码是同一痕迹而不是新节点
        same = reloaded.encode("episode", "周报模板文件路径在项目A", touch=True)
        assert same["id"] == first["id"] and len(reloaded.nodes) == 2
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_observe_episode_gate_stats():
    root = Path(tempfile.mkdtemp(prefix="laap-field-observe-"))
    try:
        field = make_field(root)
        low = field.observe_episode("今天天气一般", need_relevance=0.0, surprise=0.0,
                                    affect=0.1)
        assert low["store"] is False and low["node"] is None
        high = field.observe_episode("这个决定我自己拿主意", need_relevance=0.9,
                                     surprise=0.7, affect=0.8, verified=True)
        assert high["store"] is True and high["node"]
        assert field.gate_stats["skipped"] == 1 and field.gate_stats["stored"] == 1
        assert len(field.nodes) == 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_sync_sources_and_junk_skip():
    root = Path(tempfile.mkdtemp(prefix="laap-field-sync-"))
    try:
        class Trace:
            content = "用户说：在项目里做周报"
            timestamp = time.time()
            confidence = 0.7
            emotional_valence = 0.1

        class Episodic:
            episodes = [Trace()]

        class Semantic:
            concepts = {
                "阿澈": {"definition": "用户喜欢的人"},
                "Concept related to Concept related to X": {"definition": "Concept related to Y"},
            }

        class Procedural:
            skills = {"tool:bash": {"name": "bash", "steps": ["调用工具", "独立核验通过"],
                                    "proficiency": 0.9}}

        field = make_field(root)
        report = field.sync_sources(Episodic(), Semantic(), Procedural())
        assert report["total_nodes"] == 3, report
        kinds = sorted(node["kind"] for node in field.nodes.values())
        assert kinds == ["episode", "fact", "skill"], kinds
        facts = [node for node in field.nodes.values() if node["kind"] == "fact"]
        assert len(facts) == 1 and "阿澈" in facts[0]["text"]
        skills = [node for node in field.nodes.values() if node["kind"] == "skill"]
        assert skills and skills[0]["verified"] is True
        again = field.sync_sources(Episodic(), Semantic(), Procedural())
        assert again["added"] == 0 and len(field.nodes) == 3
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    test_encoding_gate()
    print("test_encoding_gate PASS")
    test_spreading_activation_associates_without_query_overlap()
    print("test_spreading_activation_associates_without_query_overlap PASS")
    test_need_biased_activation_and_metamemory()
    print("test_need_biased_activation_and_metamemory PASS")
    test_reconsolidation_and_persistence()
    print("test_reconsolidation_and_persistence PASS")
    test_observe_episode_gate_stats()
    print("test_observe_episode_gate_stats PASS")
    test_sync_sources_and_junk_skip()
    print("test_sync_sources_and_junk_skip PASS")
    print("test_memory_field PASS")


if __name__ == "__main__":
    main()
