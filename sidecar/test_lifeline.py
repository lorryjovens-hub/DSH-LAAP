#!/usr/bin/env python3
"""生命线测试：心跳账本、跨重启的离开时长、自适应唤醒间隔。"""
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


def stop(proc):
    ask(proc, {"id": 99, "op": "shutdown"})
    proc.stdin.close()
    proc.wait(timeout=20)


def main():
    state_dir = Path("/tmp/laap-lifeline-test-state")
    if state_dir.exists():
        shutil.rmtree(state_dir)
    state_dir.mkdir(parents=True)

    proc = spawn(state_dir)
    try:
        ask(proc, {"id": 1, "op": "ping"})
        ask(proc, {"id": 2, "op": "drift"})
        first = ask(proc, {"id": 3, "op": "state"})["data"]
        stop(proc)
    finally:
        if proc.poll() is None:
            proc.kill()

    life = first.get("lifeline") or {}
    assert life, "state 里没有 lifeline"
    assert int(life.get("wake_count", 0)) >= 1, life
    next_wake = int(life.get("next_wake_seconds", 0))
    assert 1800 <= next_wake <= 21600, next_wake
    assert life.get("last_active_iso"), life
    assert float(life.get("last_gap_s", -1)) >= 0, life

    # 落地检查：持久化文件里也有 lifeline，重启才能续上
    path = state_dir / "lifeform.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw.get("lifeline"), "lifeform.json 没有 lifeline"
    wake_before = int(raw["lifeline"].get("wake_count", 0))

    # 伪造「离开 2 小时」：last_seen 与内核时钟一起往前拨
    now = time.time()
    raw["last_seen"] = now - 2 * 3600
    raw["core"]["last_update"] = now - 2 * 3600
    raw["memory_ext"]["last_consolidated"] = now - 3 * 3600
    raw["memory_ext"]["last_forgotten"] = now - 3 * 3600
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    proc = spawn(state_dir)
    try:
        ask(proc, {"id": 1, "op": "ping"})
        ask(proc, {"id": 2, "op": "drift"})
        second = ask(proc, {"id": 3, "op": "state"})["data"]
        stop(proc)
    finally:
        if proc.poll() is None:
            proc.kill()

    life2 = second.get("lifeline") or {}
    offline = second.get("offline") or {}
    assert offline.get("summary"), offline
    assert abs(float(offline.get("hours") or 0) - 2.0) < 0.3, offline
    assert "你离开了" in offline["summary"], offline
    assert int(life2.get("wake_count", 0)) >= wake_before + 1, (wake_before, life2)
    assert float(life2.get("last_gap_s", 0)) >= 2 * 3600 - 120, life2
    assert float(life2.get("active_hours_total", 0)) >= 2.0, life2
    # 自适应唤醒仍在合法区间
    assert 1800 <= int(life2.get("next_wake_seconds", 0)) <= 21600, life2

    print(
        "test_lifeline PASS",
        json.dumps(
            {
                "wake_count": life2.get("wake_count"),
                "active_hours": life2.get("active_hours_total"),
                "gap_s": life2.get("last_gap_s"),
                "next_wake_s": life2.get("next_wake_seconds"),
                "offline_hours": offline.get("hours"),
            },
            ensure_ascii=False,
        ),
    )
    shutil.rmtree(state_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
