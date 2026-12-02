#!/usr/bin/env python3
"""P3 养成系记忆自测：情节沉淀 → 语义事实 → 人格三要素 → 重开一致。

单独运行（不需要 pytest）：
    /root/workspace/.venv-laap/bin/python sidecar/test_cultivation.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from laap_cultivation import CultivationStore, topic_tokens  # noqa: E402


def read_facts(root: Path) -> dict:
    """按 key 合并读取语义层（jsonl 只增，同 key 后写的覆盖先写的）。"""
    facts = {}
    path = root / "facts.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            fact = json.loads(line)
            facts[fact["key"]] = fact
    return facts


def main() -> int:
    # 0. 分词：2-gram 去停用词，常见主题词能提到
    grams = topic_tokens("我的哲学和电影")
    assert "哲学" in grams and "电影" in grams, grams
    assert "我的" not in grams, grams
    assert "喜欢" not in topic_tokens("我喜欢哲学"), topic_tokens("我喜欢哲学")

    with tempfile.TemporaryDirectory() as raw:
        root = Path(raw) / "cultivation"
        store = CultivationStore(root)

        # 1. record 3 轮：哲学/电影 每轮各出现一次；停用词高频出现但不该成主题
        turns = [
            (
                "我最近在读哲学，也喜欢看电影，想和你聊聊电影和哲学。",
                "我陪你聊：哲学是提问，电影是光影。",
                "curious",
                {"certainty": 0.5, "relatedness": 0.7},
            ),
            (
                "哲学让我想到存在，电影里的光影很美；我还是想聊哲学。",
                "存在和光影都值得慢一点看。",
                "neutral",
                {"certainty": 0.6},
            ),
            (
                "我们在谈哲学和电影，这让我觉得很开心。",
                "那就继续，从电影里的一个镜头说起。",
                "joyful",
                None,
            ),
        ]
        for index, (user_text, assistant_text, mood, needs) in enumerate(turns, start=1):
            result = store.record_turn(
                index, user_text, assistant_text, mood=mood, needs=needs
            )
            assert result["ok"] is True
            assert result["turns"] == index, result
        assert (root / "turns.jsonl").exists()
        assert (root / "state.json").exists()

        topics = store.top_topics(limit=50)
        assert "哲学" in topics and "电影" in topics, topics
        for stop in ("我们", "喜欢", "觉得", "这个", "你聊", "我的"):
            assert stop not in topics, (stop, topics)

        # 2. 巩固前：life_line 只报天数/次数，不声称"我记住你在意"，也不泄露原始 2-gram
        raw_line = store.life_line()
        assert "我记住你在意" not in raw_line, raw_line
        assert "哲学" not in raw_line and "电影" not in raw_line, raw_line
        assert "聊过 3 次" in raw_line, raw_line

        # 3. consolidate：出现 >= 3 轮的主题固化成事实，带 evidence / first_seen
        first = store.consolidate(min_count=3)
        assert first["new_facts"] >= 2, first
        assert first["total_facts"] >= 2, first
        facts = read_facts(root)
        assert "topic:哲学" in facts and "topic:电影" in facts, sorted(facts)
        assert facts["topic:哲学"]["evidence"] == 3, facts["topic:哲学"]
        assert facts["topic:哲学"]["first_seen"], facts["topic:哲学"]
        assert facts["topic:哲学"]["kind"] == "topic"

        # 幂等：没有新证据时不再产生新事实
        again = store.consolidate(min_count=3)
        assert again["new_facts"] == 0, again
        assert again["total_facts"] == first["total_facts"], again

        # 4. personality：确定性、可复现、吃 self_model / bond
        snapshot_a = store.personality()
        snapshot_b = store.personality()
        assert snapshot_a == snapshot_b, "personality 不可复现"
        values = snapshot_a["values_hint"]
        assert set(values) == {"honesty", "curiosity", "relatedness"}, values
        assert all(0.0 <= value <= 1.0 for value in values.values()), values

        fed = store.personality(
            {
                "actions": 10,
                "success_rate": 0.8,
                "self_efficacy": 0.72,
                "samples": 8,
                "ece": 0.1,
                "bias": 0.05,
                "verdict": "calibrated",
            },
            {"available": True, "summary": "依恋阶段: 初识 (亲密度 8/100)。相识 0 天。"},
        )
        assert fed["calibration"]["actions"] == 10, fed
        assert fed["calibration"]["samples"] == 8, fed
        assert abs(fed["bond"]["closeness"] - 0.08) < 1e-9, fed["bond"]
        assert fed["bond"]["stage"] == "初识", fed["bond"]
        assert fed["bond"]["available"] is True
        assert fed["values_hint"]["honesty"] >= values["honesty"], fed["values_hint"]
        assert fed["days_known"] >= 1

        # 5. life_line / summary：只展示已巩固事实
        line = store.life_line()
        assert line, "life_line 为空"
        assert "相识" in line and "哲学" in line, line
        assert "我记住你在意：哲学、电影" in line, line
        summary = store.summary()
        for key in ("turns", "facts", "days", "personality", "life_line"):
            assert key in summary, key
        assert summary["turns"] == 3, summary
        assert summary["facts"] >= 2, summary

        # 6. 重开：天数/次数/事实/人格读回一致
        reopened = CultivationStore(root)
        reopened_summary = reopened.summary()
        assert reopened_summary["turns"] == summary["turns"], reopened_summary
        assert reopened_summary["days"] == summary["days"], reopened_summary
        assert reopened_summary["facts"] == summary["facts"], reopened_summary
        assert reopened.life_line() == store.life_line()
        assert reopened.personality() == snapshot_a

        # 7. 落盘形态：jsonl 只增、无残留 .tmp、state.json 可读
        assert len((root / "turns.jsonl").read_text(encoding="utf-8").strip().splitlines()) == 3
        assert not list(root.glob("*.tmp")), list(root.glob("*.tmp"))
        state = json.loads((root / "state.json").read_text(encoding="utf-8"))
        assert state["turns"] == 3 and state["version"] == 1, state
        assert state["first_seen"] and state["last_seen"], state
        assert state["min_evidence"] == 3, state  # consolidate 的门槛被记住，life_line 才认事实

        # 8. 跨实例继续长：第 4 轮累计，主题计数继续增长
        reopened.record_turn(
            4,
            "再多聊一点电影，电影和哲学都让我着迷。",
            "嗯，光影继续。",
            mood="joyful",
            needs={"relatedness": 0.8},
        )
        assert reopened.summary()["turns"] == 4
        assert reopened.top_topics(limit=3)[0] in ("哲学", "电影"), reopened.top_topics(limit=3)
        assert read_facts(root)["topic:电影"]["evidence"] == 3  # 巩固只认已记账证据
        bumped = reopened.consolidate(min_count=3)
        assert bumped["total_facts"] == first["total_facts"], bumped
        assert read_facts(root)["topic:电影"]["evidence"] == 4, read_facts(root)["topic:电影"]

        # 9. evidence 门槛：consolidate(min_count) 决定 life_line 认不认这些事实
        root2 = Path(raw) / "cultivation_threshold"
        s2 = CultivationStore(root2)
        s2.record_turn(1, "最近在做陶艺。", "陶艺要慢慢来。", mood="neutral")
        s2.record_turn(2, "陶艺让我安静下来。", "安静是好事。", mood="neutral")
        assert "我记住你在意" not in s2.life_line(), s2.life_line()
        strict = s2.consolidate(min_count=3)  # 只 2 轮 < 3 → 0 条事实
        assert strict["new_facts"] == 0 and strict["total_facts"] == 0, strict
        assert "我记住你在意" not in s2.life_line(), s2.life_line()
        loose = s2.consolidate(min_count=2)  # 达门槛 → 事实出现
        assert loose["new_facts"] >= 1, loose
        line2 = s2.life_line()
        assert "我记住你在意" in line2 and "陶艺" in line2, line2
        # 门槛持久化：重开后仍按 evidence>=2 认事实
        s2_reopened = CultivationStore(root2)
        assert "我记住你在意" in s2_reopened.life_line(), s2_reopened.life_line()
        assert s2_reopened.summary()["facts"] == loose["total_facts"]

        # 10. 单次出现的专名不进记忆：原始 2-gram 噪声不冒充偏好
        root3 = Path(raw) / "cultivation_noise"
        s3 = CultivationStore(root3)
        s3.record_turn(1, "最近在读塔可夫斯基的日记。", "他是个耐心的导演。", mood="contemplative")
        line3 = s3.life_line()
        assert "我记住你在意" not in line3, line3
        for fragment in ("塔可", "可夫", "斯基"):
            assert fragment not in line3, line3
        assert s3.consolidate(min_count=3)["new_facts"] == 0

        print("PASS: P3 养成系记忆（3 轮沉淀 → 2 条语义事实 → 重开一致 → 人格可复现）")
        print("  life_line =", store.life_line())
        print(
            "  values_hint =",
            snapshot_a["values_hint"],
            "days_known =",
            snapshot_a["days_known"],
        )
        print("  evidence 门槛 = 2 轮陶艺：min_count=3 → 0 条 / min_count=2 → 1 条；单次专名不泄漏")
    return 0


if __name__ == "__main__":
    sys.exit(main())
