#!/usr/bin/env python3
"""G2 外部真值测试：独立复核（不信工具自报）。"""
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from laap_eval import GroundTruth, resolve_outcome  # noqa: E402


def main():
    root = Path(tempfile.mkdtemp(prefix="laap-gt-"))
    try:
        gt = GroundTruth(root)
        target = root / "x.txt"

        # 1) 写文件：事前不存在，事后出现 → 独立判定成功
        pre = gt.snapshot("write", {"file_path": str(target)})
        assert pre.get("exists") is False, pre
        target.write_text("hello", encoding="utf-8")
        verdict = gt.adjudicate("write", {"file_path": str(target)}, True, "", pre)
        assert verdict["score"] == 1.0, verdict
        assert verdict["independent"] is True, verdict

        # 2) 声称写了但文件没变 → 独立判定失败（自报成功也没用）
        pre = gt.snapshot("write", {"file_path": str(target)})
        verdict = gt.adjudicate("write", {"file_path": str(target)}, True, "", pre)
        assert verdict["score"] == 0.0, verdict
        assert verdict["agreed"] is False, verdict

        # 3) 读不存在的文件
        pre = gt.snapshot("read", {"path": str(root / "missing.txt")})
        verdict = gt.adjudicate("read", {"path": str(root / "missing.txt")}, True, "", pre)
        assert verdict["score"] == 0.0, verdict

        # 4) shell：读真实退出码，不信自报
        verdict = gt.adjudicate("bash", {"command": "false"}, True, "boom [exit code: 2]")
        assert verdict["score"] == 0.0, verdict
        assert any("退出码" in item for item in verdict["evidence"]), verdict
        verdict = gt.adjudicate("bash", {"command": "true"}, True, "ok [exit code: 0]")
        assert verdict["score"] == 1.0, verdict

        # 5) 没有独立证据 → 不下结论（None，而不是默认成功）
        verdict = gt.adjudicate("todo_write", {}, True, "done")
        assert verdict["score"] is None, verdict
        assert verdict["independent"] is False, verdict

        # 6) 环境报错本身就是证据
        verdict = gt.adjudicate("unknown_tool", {}, False, "")
        assert verdict["score"] == 0.0, verdict

        # 7) 结果口径：独立真值优先；执行层 OK 只是「调用没报错」
        shell = gt.adjudicate("bash", {"command": "false"}, True, "boom [exit code: 1]")
        resolved = resolve_outcome(shell, True)
        assert resolved["success"] is False, resolved
        assert resolved["basis"] == "independent", resolved
        assert resolve_outcome(shell, False)["success"] is False
        unverified = {"score": None, "independent": False, "evidence": []}
        assert resolve_outcome(unverified, True) == {
            "success": True, "basis": "unverified_execution_ok", "independent": False, "score": 1.0
        }, resolve_outcome(unverified, True)
        assert resolve_outcome(unverified, False)["basis"] == "execution_failure"
        stats = gt.stats_view()
        assert stats["independent"] >= 4, stats
        assert stats["disagreements"] >= 1, stats
        print("test_eval PASS", stats["n"], "verdicts,", stats["disagreements"], "disagreements")
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
