#!/usr/bin/env python3
"""Tool-hook args as JSON string still produce independent file verification."""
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


def test_file_write_independent_with_string_args():
    root = Path(tempfile.mkdtemp(prefix="laap-tool-args-"))
    try:
        target = root / "artifact.txt"
        args = json.dumps({"file_path": str(target), "content": "verified"}, ensure_ascii=False)
        env = dict(os.environ)
        env.update({"LAAP_BODY_PORT": "0"})
        proc = subprocess.Popen(
            [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
             "--state-dir", str(root / "state"), "--model-id", "tool-args-test"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env,
        )
        def ask(req):
            proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())
        pre = ask({"id": 1, "op": "tool_predict", "params": {"tool": "write", "args": args}})
        assert pre["ok"] and pre["data"]["pre"].get("path") == str(target), pre
        target.write_text("verified", encoding="utf-8")
        post = ask({"id": 2, "op": "tool_verify", "params": {
            "tool": "write", "ok": True, "output": "written", "args": args}})
        assert post["ok"], post
        outcome = post["data"]["outcome"]
        assert outcome["independent"] is True, outcome
        assert outcome["basis"] == "independent", outcome
        verdict = post["data"]["verdict"]
        assert verdict["independent"] is True and verdict["score"] == 1.0, verdict
        ask({"id": 3, "op": "shutdown"})
        proc.stdin.close()
        assert proc.wait(timeout=30) == 0, proc.stderr.read()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    test_file_write_independent_with_string_args()
    print("test_tool_args PASS")


if __name__ == "__main__":
    main()
