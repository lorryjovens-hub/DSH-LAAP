#!/usr/bin/env python3
"""8 内核注册表测试：归属、体检状态、能力注册表、回路体检。"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from laap_kernels import KERNEL_LABELS, KERNEL_ORDER, LOOP_STAGES, KernelRegistry  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def unit() -> None:
    registry = KernelRegistry()
    # 空壳 → 有模块 → 有 provider
    assert registry.snapshot()["kernels"]["life"]["status"] == "stub"
    registry.wire("life", "laap_identity")
    assert registry.snapshot()["kernels"]["life"]["status"] == "partial"
    registry.wire("life", "laap_identity", lambda: {"anchor": "test"})
    snapshot = registry.snapshot()
    assert snapshot["kernels"]["life"]["status"] == "wired", snapshot
    assert snapshot["kernels"]["life"]["metrics"], snapshot
    # 8 个内核齐全
    assert set(snapshot["kernels"]) == set(KERNEL_ORDER), snapshot
    assert len(KERNEL_ORDER) == 8 and len(LOOP_STAGES) == 10
    # 能力 → 内核归属
    registry.bind_capability("memory.remember", "memory", "dsh", "L1")
    registry.bind_capability("shell.exec", "action", "dsh", "L3")
    assert registry.snapshot()["capabilities"]["memory.remember"]["kernel"] == "memory"
    # 回路体检
    registry.set_loop([(stage, "ok" if index < 7 else "partial", "test") for index, stage in enumerate(LOOP_STAGES)])
    snapshot = registry.snapshot()
    assert snapshot["loop_ok"] == 7, snapshot
    assert abs(snapshot["loop_score"] - 0.7) < 1e-6, snapshot
    assert "8 内核已接 1 个" in registry.headline(), registry.headline()
    print("test_kernels unit PASS", registry.headline())


def integration() -> None:
    state_dir = Path(tempfile.mkdtemp(prefix="laap-kernels-"))
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT), "--state-dir", str(state_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    def ask(req):
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    try:
        assert ask({"id": 1, "op": "ping"})["ok"] is True
        ask({"id": 2, "op": "perceive", "params": {"text": "你好，今天做点有用的事", "role": "user"}})
        kernels = ask({"id": 3, "op": "kernels"})["data"]
        assert kernels["total"] == 8, kernels
        assert kernels["wired"] == 8, kernels
        assert kernels["loop_total"] == 10, kernels
        assert kernels["loop_ok"] >= 3, kernels
        assert len(kernels["capabilities"]) >= 11, kernels
        assert kernels["coverage"] == 1.0, kernels
        # 总线：感知产生了事件
        bus = ask({"id": 4, "op": "bus", "params": {"limit": 5}})["data"]
        assert bus["seq"] >= 1, bus
        assert "perception.user" in bus["counts"], bus
        # 状态里带内核与总线（注入可用）
        state = ask({"id": 5, "op": "state"})["data"]
        assert state["kernels"]["wired"] == 8, state["kernels"]
        assert state["bus"]["seq"] >= 1, state["bus"]
        ask({"id": 6, "op": "shutdown"})
        proc.stdin.close()
        assert proc.wait(timeout=20) == 0, proc.stderr.read()
        print("test_kernels integration PASS", {"wired": kernels["wired"], "loop": f"{kernels['loop_ok']}/{kernels['loop_total']}",
                                                "caps": len(kernels["capabilities"]), "events": bus["seq"]})
    finally:
        if proc.poll() is None:
            proc.kill()
        shutil.rmtree(state_dir, ignore_errors=True)


if __name__ == "__main__":
    unit()
    integration()
