#!/usr/bin/env python3
"""G4 离线分段演化测试：关机 6 小时 → 按时段补算 + 睡眠期巩固 + 归来摘要。"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def spawn(state_dir):
    return subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT), "--state-dir", str(state_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def ask(proc, req):
    proc.stdin.write(json.dumps(req) + "\n")
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())


def main():
    state_dir = Path("/tmp/laap-offline-test-state")
    if state_dir.exists():
        shutil.rmtree(state_dir)
    state_dir.mkdir(parents=True)

    proc = spawn(state_dir)
    try:
        ask(proc, {"id": 1, "op": "ping"})
        before = ask(proc, {"id": 2, "op": "state"})["data"]
        ask(proc, {"id": 3, "op": "shutdown"})
        proc.stdin.close()
        proc.wait(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()

    # 伪造"关机 6 小时"：last_seen / 内核时钟 / 上次巩固时间都往前拨
    path = state_dir / "lifeform.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    now = time.time()
    data["last_seen"] = now - 6 * 3600
    data["core"]["last_update"] = now - 6 * 3600
    data.setdefault("memory_ext", {})["last_consolidated"] = now - 7 * 3600
    data["memory_ext"]["last_forgotten"] = now - 13 * 3600
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    proc = spawn(state_dir)
    try:
        ask(proc, {"id": 1, "op": "ping"})
        drifted = ask(proc, {"id": 2, "op": "drift"})
        after = ask(proc, {"id": 3, "op": "state"})["data"]
        ask(proc, {"id": 4, "op": "shutdown"})
        proc.stdin.close()
        proc.wait(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()

    offline = after.get("offline") or {}
    assert offline.get("stepped", 0) >= 5, offline
    assert abs(float(offline.get("hours") or 0) - 6.0) < 0.5, offline
    assert offline.get("summary"), offline
    assert "你离开了" in offline["summary"], offline
    assert offline.get("consolidated", 0) >= 1, offline
    # 需求真的掉了（不是原样冻结）
    drops = [before["needs"][need] - after["needs"][need] for need in before["needs"]]
    assert max(drops) > 0.01, (before["needs"], after["needs"])
    # 断点续接：连续性指纹还在
    assert after.get("continuity"), after.get("continuity")
    # 工作空间在离线后仍然工作
    assert "workspace" in after, after
    print("test_offline PASS", json.dumps({"hours": offline["hours"], "stepped": offline["stepped"],
                                           "consolidated": offline["consolidated"],
                                           "forgot": offline.get("forgotten")}, ensure_ascii=False))
    shutil.rmtree(state_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
