#!/usr/bin/env python3
"""Reflect writes a concise user+assistant turn summary into episodic memory."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PYTHON = Path(sys.executable)
LAAP_ROOT = Path("/root/workspace/laap-AGI")


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "turn-memory-test"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    )
    out = []
    for request in requests:
        proc.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        out.append(json.loads(proc.stdout.readline()))
    proc.stdin.close()
    code = proc.wait(timeout=30)
    return out, code, proc.stderr.read()


def test_reflect_turn_summary_recallable():
    state = Path(tempfile.mkdtemp(prefix="laap-turn-memory-"))
    try:
        out, code, err = _run_session(state, [
            {"id": 1, "op": "perceive", "params": {
                "text": "请帮我把版本号核对一下，确认构建通过", "role": "user"}},
            {"id": 2, "op": "reflect", "params": {
                "output": "我核对了版本号并运行了构建自检", "success": True,
                "connection": True}},
            {"id": 3, "op": "recall", "params": {
                "query": "版本号 构建自检", "limit": 6}},
            {"id": 4, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in out:
            assert item.get("ok") is True, item
        results = out[2]["data"]["results"]
        texts = [str(r.get("text") or "") for r in results]
        assert any("我：我核对了版本号" in text or "确认构建通过" in text for text in texts), texts
        assert any("我：我核对了版本号并运行了构建自检" in text for text in texts), texts
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_reflect_turn_summary_recallable()
    print("test_turn_memory PASS")


if __name__ == "__main__":
    main()
