#!/usr/bin/env python3
"""认知总线测试：类型化事件、订阅分发、事件溯源、落盘重放。"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from laap_bus import CognitiveBus, kernel_of  # noqa: E402


def main():
    root = Path(tempfile.mkdtemp(prefix="laap-bus-"))
    try:
        bus = CognitiveBus(root)
        seen = []
        # 前缀订阅：learning.* 的订阅者只收到学习事件
        bus.subscribe("learning", lambda event: seen.append(("learning", event["topic"])))
        bus.subscribe("perception", lambda event: seen.append(("perception", event["topic"])))
        bus.publish("perception.user", {"chars": 5})
        bus.publish("learning.prediction", {"tool": "write", "p": 0.8})
        bus.publish("learning.verification", {"brier": 0.04})
        bus.publish("life.tick", {})
        assert seen == [("perception", "perception.user"), ("learning", "learning.prediction"), ("learning", "learning.verification")], seen
        summary = bus.summary()
        assert summary["seq"] == 4, summary
        assert summary["counts"]["learning.prediction"] == 1, summary
        assert summary["by_kernel"]["learning"] == 2, summary
        assert kernel_of("memory.consolidate") == "memory"
        # 事件溯源：重放最近两条
        recent = bus.replay(2)
        assert [e["topic"] for e in recent] == ["learning.verification", "life.tick"], recent
        assert bus.replay(10, "learning.")[0]["payload"]["tool"] == "write"
        # 落盘 + 重开：序号与计数恢复（事件溯源）
        bus2 = CognitiveBus(root)
        assert bus2.seq == 4, bus2.seq
        assert bus2.counts.get("perception.user") == 1, bus2.counts
        # 事件里有 kernel 归属
        assert all(event["kernel"] for event in bus2.replay(10)), bus2.replay(1)
        print("test_bus PASS", bus2.summary()["counts"])
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
