#!/usr/bin/env python3
"""G5 显著性竞争测试：高显著性胜出、落选有记录、重复项被抑制。"""
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from laap_workspace import SalienceWorkspace  # noqa: E402


def main():
    root = Path(tempfile.mkdtemp(prefix="laap-ws-"))
    try:
        ws = SalienceWorkspace(root / "state.json")
        candidates = [
            {"id": "need:certainty", "kind": "need", "text": "certainty 缺 0.90", "base": 1.0, "why": "需求被剥夺"},
            {"id": "wm:noise", "kind": "working_memory", "text": "背景噪音", "base": 0.15, "why": "此刻在想的"},
            {"id": "commit:abc", "kind": "commitment", "text": "我说过还没做：写周报", "base": 0.85, "why": "承诺未兑现"},
        ]
        result = ws.compete(candidates, top_k=2)
        ids = [w["id"] for w in result["winners"]]
        assert ids[0] == "need:certainty", result
        assert "commit:abc" in ids, result
        assert any(s["id"] == "wm:noise" for s in result["suppressed"]), result
        assert result["margin"] is not None, result

        # 重复竞争：被反复选中的项新颖度下降（抑制）
        first_novelty = next(w for w in result["winners"] if w["id"] == "need:certainty")["novelty"]
        for _ in range(3):
            again = ws.compete(candidates, top_k=2)
        later = next(w for w in again["winners"] if w["id"] == "need:certainty")
        assert later["novelty"] < first_novelty, (first_novelty, later["novelty"])

        # 持久化：重开还能记住历史（避免每次重启都"新鲜"）
        ws2 = SalienceWorkspace(root / "state.json")
        resumed = ws2.compete(candidates, top_k=1)
        assert resumed["winners"][0]["novelty"] < 1.0, resumed
        summary = ws.summary()
        assert summary["candidates"] == 3 and summary["items"], summary
        print("test_workspace PASS", {"candidates": summary["candidates"], "budget": summary["budget"]})
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
