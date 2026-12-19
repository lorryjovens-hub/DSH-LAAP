#!/usr/bin/env python3
"""Memory quality: junk filters, compact index migration, recall merge, cleanup."""
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_memory_quality import (  # noqa: E402
    LexicalMemoryIndex,
    cleanup_engines,
    cleanup_state_dict,
    cleanup_state_dir,
    contains_junk_marker,
    is_junk_concept,
    is_junk_phrase,
    merge_recall,
)


def test_junk_filters():
    junk = ["户说", "cu", "ur", "rr", "en", "nt", "ru", "un", "ti", "la", "ds", "sh",
            "h-", "ed", "el", "amp", "related_to", "继续", "事实", "用户说",
            "Concept related to 猫", "反复出现于 4 段经历（最长频繁子串），例如：..."]
    for text in junk:
        assert is_junk_phrase(text), text
    good = ["手机", "项目", "文件", "记忆", "阿澈", "openmotion", "dsh-laap", "runtime",
            "github.com", "kernel_adapter.py", "laap", "dsh"]
    for text in good:
        assert not is_junk_phrase(text), text
    assert is_junk_concept("Concept related to Concept related to 猫", "Concept related to 猫")
    assert is_junk_concept("反复出现于 4 段经历", "反复出现于 4 段经历")
    assert not is_junk_concept("用户", "Concept related to 猫")
    assert not is_junk_concept("阿澈", "用户喜欢的人")
    assert contains_junk_marker("事实：反复出现于 4 段经历")
    assert not contains_junk_marker("用户说：今天状态不错")


def test_lexical_index_migration_and_recall():
    root = Path(tempfile.mkdtemp(prefix="laap-lex-"))
    try:
        path = root / "semantic_index.json"
        legacy = {
            "memories": [
                {"id": "a", "text": "用户说：帮我写周报", "timestamp": "2026-12-19T00:00:00+00:00",
                 "embedding": [0.0] * 500, "meta": {"kind": "conversation"}},
                {"id": "b", "text": "用户说：帮我写周报", "timestamp": "2026-12-19T01:00:00+00:00",
                 "embedding": [0.0] * 500, "meta": {"kind": "conversation"}},
                {"id": "c", "text": "事实：反复出现于 4 段经历", "embedding": [0.0] * 500,
                 "meta": {}},
                {"id": "d", "text": "用户说：项目进度到哪了", "embedding": [0.0] * 500,
                 "meta": {}},
            ],
            "updated": "old",
        }
        path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        old_bytes = path.stat().st_size
        index = LexicalMemoryIndex(path)
        assert index.migrated is True
        assert index.error == ""
        assert len(index.memories) == 2, index.memories
        assert index.memories[0]["text"] == "用户说：帮我写周报"
        assert "embedding" not in index.memories[0]
        assert path.stat().st_size < old_bytes
        raw = json.loads(path.read_text(encoding="utf-8"))
        assert raw["schema"] == LexicalMemoryIndex.SCHEMA
        assert all("embedding" not in item for item in raw["memories"])
        assert index.add("用户说：帮我写周报") is False  # 去重
        assert index.add("事实：反复出现于 4 段经历") is False  # 垃圾
        assert index.add("用户说：帮我写周报的第二版") is True
        hits = index.recall("周报", top_k=3)
        assert hits and "周报" in hits[0]["text"], hits
        stats = index.stats()
        assert stats["entries"] == 3 and stats["bytes"] > 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_merge_recall_dedup_and_trust():
    now = 1_800_000_000.0
    groups = [
        ("episodic", [
            {"kind": "episodic", "text": "用户说：项目进度", "score": 0.9, "ts": now - 60},
            {"kind": "episodic", "text": "用户说：项目进度", "score": 0.2, "ts": now - 60},
            {"kind": "episodic", "text": "事实：反复出现于 4 段经历", "score": 1.0},
        ]),
        ("vault", [
            {"kind": "vault:conversation", "text": "用户说：项目进度", "score": 0.7,
             "ts": now, "source": "user_said"},
            {"kind": "vault:semantic", "text": "阿澈喜欢技术", "score": 0.4,
             "ts": now - 86400, "source": "tool_verified"},
        ]),
        ("semantic", [{"kind": "semantic", "text": "用户：项目相关", "score": 0.5}]),
    ]
    merged = merge_recall(groups, query="项目", now=now, limit=5)
    texts = [item["text"] for item in merged]
    assert len(texts) == len(set(texts)) == 3, texts  # 重复合并、垃圾剔除
    assert all("反复出现于" not in text for text in texts)
    assert all(item["score"] <= 1.5 for item in merged)
    # 带 user_said 来源与更新的记录应比同题低可信/旧记录更靠前
    duplicate = [item for item in merged if item["text"] == "用户说：项目进度"][0]
    assert duplicate["source"] == "user_said"
    assert merged[0]["text"] == "用户说：项目进度", merged
    assert merged.index(duplicate) <= 1
    assert len(merge_recall(groups, query="项目", now=now, limit=1)) == 1


def test_cleanup_state_dict_and_engines():
    state = {
        "memory": {
            "facts": [
                {"subject": "用户", "predicate": "概念", "object": "Concept related to 猫"},
                {"subject": "Concept related to Concept related to 猫", "predicate": "概念",
                 "object": "Concept related to 猫"},
                {"subject": "反复出现于 4 段经历（最长频繁子串）", "predicate": "概念",
                 "object": "反复出现于 4 段经历"},
                {"subject": "用户", "predicate": "概念", "object": "Concept related to 猫"},
            ],
            "episodic": [
                {"content": "用户说：你好"}, {"content": "用户说：你好"},
                {"content": "用户说：再见"},
            ],
            "skills": [],
        },
        "memory_ext": {"auto_concepts": ["户说", "cu", "rr", "手机", "手机", "项目", "en"]},
    }
    report = cleanup_state_dict(state)
    assert report["facts_before"] == 4 and report["facts_after"] == 1, report
    assert report["facts_removed"] == 3
    assert report["auto_concepts_before"] == 7 and report["auto_concepts_after"] == 2, report
    assert report["episodic_duplicates_removed"] == 1
    assert state["memory"]["facts"][0]["subject"] == "用户"
    assert state["memory_ext"]["auto_concepts"] == ["手机", "项目"]

    class FakeSemantic:
        concepts = {
            "用户": {"definition": "Concept related to 猫"},
            "Concept related to Concept related to X": {"definition": "Concept related to Y"},
            "阿澈": {"definition": "用户"},
        }
        relations = {
            "用户": [("Concept related to Concept related to X", "related", 1.0)],
            "阿澈": [("用户", "related", 1.0)],
            "Concept related to Concept related to X": [("用户", "related", 1.0)],
        }

    class FakeExt:
        auto_concepts = ["户说", "手机", "en", "项目"]

    class FakeEpisode:
        def __init__(self, content):
            self.content = content

    class FakeEpisodic:
        episodes = [FakeEpisode("用户说：a"), FakeEpisode("用户说：a"), FakeEpisode("用户说：b")]

    sem, ext, epi = FakeSemantic(), FakeExt(), FakeEpisodic()
    rep = cleanup_engines(sem, ext, epi)
    assert rep["concepts_removed"] == 1, rep
    assert "用户" in sem.concepts and "阿澈" in sem.concepts
    assert "Concept related to Concept related to X" not in sem.concepts
    assert all(edge[0] != "Concept related to Concept related to X"
               for edges in sem.relations.values() for edge in edges)
    assert ext.auto_concepts == ["手机", "项目"]
    assert len(epi.episodes) == 2


def test_cleanup_state_dir_dry_run_and_apply():
    root = Path(tempfile.mkdtemp(prefix="laap-gc-"))
    try:
        life = {
            "persona": {"name": "LAAP"},
            "memory": {"facts": [
                {"subject": "用户", "predicate": "概念", "object": "Concept related to 猫"},
                {"subject": "x", "predicate": "概念", "object": "反复出现于 4 段经历"},
            ], "episodic": [], "skills": []},
            "memory_ext": {"auto_concepts": ["cu", "手机"]},
        }
        (root / "lifeform.json").write_text(json.dumps(life, ensure_ascii=False), encoding="utf-8")
        index = {"memories": [
            {"text": "用户说：项目", "timestamp": "2026-12-19T00:00:00+00:00",
             "embedding": [0.0] * 500, "meta": {}},
            {"text": "事实：反复出现于 4 段经历", "embedding": [0.0] * 500, "meta": {}},
        ], "updated": "old"}
        (root / "semantic_index.json").write_text(json.dumps(index, ensure_ascii=False),
                                                   encoding="utf-8")
        before_life = (root / "lifeform.json").read_text(encoding="utf-8")
        before_index = (root / "semantic_index.json").read_text(encoding="utf-8")
        dry = cleanup_state_dir(root, apply=False)
        assert dry["apply"] is False and dry["changed"] is True, dry
        assert (root / "lifeform.json").read_text(encoding="utf-8") == before_life
        assert (root / "semantic_index.json").read_text(encoding="utf-8") == before_index
        applied = cleanup_state_dir(root, apply=True)
        assert applied["changed"] is True and applied["backup_dir"]
        backup = Path(applied["backup_dir"])
        assert (backup / "lifeform.json").exists()
        assert (backup / "semantic_index.json").exists()
        cleaned_life = json.loads((root / "lifeform.json").read_text(encoding="utf-8"))
        assert len(cleaned_life["memory"]["facts"]) == 1
        assert cleaned_life["memory_ext"]["auto_concepts"] == ["手机"]
        cleaned_index = json.loads((root / "semantic_index.json").read_text(encoding="utf-8"))
        assert cleaned_index["schema"] == LexicalMemoryIndex.SCHEMA
        assert len(cleaned_index["memories"]) == 1
        assert "embedding" not in cleaned_index["memories"][0]
        # 幂等：再次清理不再改动
        again = cleanup_state_dir(root, apply=False)
        assert again["changed"] is False, again
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    test_junk_filters()
    print("test_junk_filters PASS")
    test_lexical_index_migration_and_recall()
    print("test_lexical_index_migration_and_recall PASS")
    test_merge_recall_dedup_and_trust()
    print("test_merge_recall_dedup_and_trust PASS")
    test_cleanup_state_dict_and_engines()
    print("test_cleanup_state_dict_and_engines PASS")
    test_cleanup_state_dir_dry_run_and_apply()
    print("test_cleanup_state_dir_dry_run_and_apply PASS")
    print("test_memory_quality PASS")


if __name__ == "__main__":
    main()
