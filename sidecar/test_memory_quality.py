#!/usr/bin/env python3
"""G3 巩固质量测试：专有名词不被切成 2-gram 碎片。"""
import sys
import tempfile
import shutil
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from laap_memory_ext import MemoryExt, frequent_phrases  # noqa: E402


class FakeSemantic:
    def __init__(self):
        self.concepts = {}
        self.facts = []

    def encode_concept(self, concept_id, definition, category="auto", attributes=None):
        self.concepts[concept_id] = {"definition": definition, "attributes": attributes or {}}

    def encode_fact(self, subject, predicate, obj, confidence=0.5):
        self.facts.append((subject, predicate, obj, confidence))


class FakeEpisodic:
    def __init__(self, texts):
        self.episodes = [SimpleNamespace(content=text, timestamp=0.0, priority="relevant", confidence=0.8, strength=0.5) for text in texts]


def main():
    # 1) 最长频繁子串：专有名词整体保留
    texts = ["塔可夫斯基是我的偶像", "塔可夫斯基拍过镜子", "塔可夫斯基的电影有诗意"]
    phrases = dict(frequent_phrases(texts, min_support=3))
    assert "塔可夫斯基" in phrases, phrases
    assert "塔可" not in phrases, phrases  # 不再产出 2-gram 碎片

    # 2) 巩固落地：概念表里是完整名词，不是碎片
    semantic = FakeSemantic()
    episodic = FakeEpisodic(texts + ["用户说：塔可夫斯基很伟大"])
    ext = MemoryExt(episodic, semantic)
    result = ext.consolidate(now=1.0, window=20, min_support=3)
    assert result["concepts_added"] >= 1, result
    assert "塔可夫斯基" in semantic.concepts, list(semantic.concepts)
    assert not any(concept in ("塔可", "可夫", "斯基") for concept in semantic.concepts), list(semantic.concepts)

    # 3) 英文词也保留
    texts_en = ["laap kernel is stable", "laap kernel is local", "laap kernel is clean"]
    phrases_en = dict(frequent_phrases(texts_en, min_support=3))
    assert "laap" in phrases_en, phrases_en
    print("test_memory_quality PASS", {"concepts": list(semantic.concepts)[:6], "phrases": list(phrases)[:6]})


if __name__ == "__main__":
    main()
