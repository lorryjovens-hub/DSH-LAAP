#!/usr/bin/env python3
"""G1 预测—核验—修正环测试：事前预测、事后 Brier、校准分桶。"""
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from laap_predict import PredictionLedger  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def unit() -> None:
    root = Path(tempfile.mkdtemp(prefix="laap-pred-"))
    try:
        ledger = PredictionLedger(root)
        # 事前预测 90% 会成功，实际失败 → Brier 0.81
        ledger.predict("bash", {"command": "x"}, prior=0.9, why="测试先验")
        result = ledger.verify("bash", False, outcome_score=0.0)
        assert result["ok"] is True, result
        assert abs(result["brier"] - 0.81) < 1e-6, result
        assert abs(result["mean_abs_error"] - 0.9) < 1e-6, result
        # 没有事前预测 → 明确拒绝，而不是事后补一个
        assert ledger.verify("write", True).get("reason") == "no_prediction"
        # 好预测：Brier 小
        for _ in range(4):
            ledger.predict("read", {}, prior=0.8)
            ledger.verify("read", True, outcome_score=1.0)
        stats = ledger.stats_view()
        assert stats["n"] == 5, stats
        assert stats["mean_brier"] is not None and stats["mean_brier"] < 0.2, stats
        assert stats["skill"] is not None, stats
        assert len(stats["buckets"]) >= 1, stats
        # 核验来源可区分：独立真值 / 执行层未核验 / 执行失败
        ledger.predict("read", {}, prior=0.8)
        ledger.verify("read", True, outcome_score=1.0, source="independent")
        ledger.predict("read", {}, prior=0.8)
        ledger.verify("read", True, source="unverified_execution_ok")
        sources = ledger.stats_view()["sources"]
        assert sources["independent"] == 1, sources
        assert sources["unverified_execution_ok"] == 1, sources
        assert sources["unspecified"] == 5, sources
        # 冷启动先验：没有 prior 时也能给出概率
        cold = ledger.predict("bash", {})
        assert 0.0 < cold["p"] < 1.0, cold
        print("test_predict unit PASS", {k: stats[k] for k in ("n", "mean_brier", "skill")})
    finally:
        shutil.rmtree(root, ignore_errors=True)


def integration() -> None:
    state = Path(tempfile.mkdtemp(prefix="laap-pred-sidecar-"))
    target = state / "artifact.txt"
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT), "--state-dir", str(state)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    def ask(req):
        proc.stdin.write(__import__("json").dumps(req) + "\n")
        proc.stdin.flush()
        return __import__("json").loads(proc.stdout.readline())

    try:
        assert ask({"id": 1, "op": "ping"})["ok"] is True
        # 先预测一次写文件（事前，文件还不存在）
        predicted = ask({"id": 2, "op": "tool_predict", "params": {"tool": "write", "args": {"file_path": str(target)}}})["data"]
        assert predicted["ok"] is True, predicted
        assert predicted["prediction"]["p"] > 0, predicted
        # 真的写，然后核验
        target.write_text("payload", encoding="utf-8")
        verified = ask({"id": 3, "op": "tool_verify", "params": {"tool": "write", "ok": True, "output": "ok", "args": {"file_path": str(target)}}})["data"]
        assert verified["ok"] is True, verified
        assert verified["verdict"]["score"] == 1.0, verified
        assert verified["prediction"]["ok"] is True, verified
        # 执行层 ok=True 但退出码非 0 → 外部真值优先，反馈必须按失败
        ask({"id": 31, "op": "tool_predict", "params": {"tool": "bash", "args": {"command": "false"}}})
        failed = ask({"id": 32, "op": "tool_verify", "params": {
            "tool": "bash", "ok": True, "output": "boom [exit code: 1]", "args": {"command": "false"}}})["data"]
        assert failed["outcome"]["success"] is False, failed
        assert failed["outcome"]["basis"] == "independent", failed
        assert failed["score"] == 0.3, failed
        assert failed["verdict"]["score"] == 0.0, failed
        state_out = ask({"id": 4, "op": "state"})["data"]
        assert state_out["predict"]["n"] >= 1, state_out["predict"]
        assert state_out["ground_truth"]["independent"] >= 1, state_out["ground_truth"]
        # 没有事前预测的核验要明说没有
        no_prior = ask({"id": 5, "op": "tool_verify", "params": {"tool": "read", "ok": True, "output": ""}})["data"]
        assert no_prior["prediction"].get("reason") == "no_prediction", no_prior
        ask({"id": 6, "op": "shutdown"})
        proc.stdin.close()
        code = proc.wait(timeout=20)
        assert code == 0, proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()
        shutil.rmtree(state, ignore_errors=True)
    print("test_predict integration PASS")


def main():
    unit()
    integration()


if __name__ == "__main__":
    main()
