#!/usr/bin/env python3
"""Secret redaction at memory surfacing, attention broadcast and stream frames."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_dynamics import DynamicsEngine  # noqa: E402
from laap_memory_quality import merge_recall  # noqa: E402
from laap_redact import redact_sensitive  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)
FAKE_GH = "ghp_" + "A" * 30
FAKE_GHPAT = "github_pat_" + "B" * 30
FAKE_SK = "sk-" + "C" * 24


def test_redaction_patterns():
    for secret in (FAKE_GH, FAKE_GHPAT, FAKE_SK, "AKIA" + "D" * 16):
        out = redact_sensitive("prefix " + secret + " suffix")
        assert secret not in out and "[REDACTED" in out, out
    out = redact_sensitive("password=supersecret token: abcdef123456")
    assert "supersecret" not in out and "abcdef123456" not in out, out
    normal = "用户喜欢项目A里的周报模板，周报每周五更新。"
    assert redact_sensitive(normal) == normal


def test_recall_and_dynamics_redact():
    groups = [("vault", [{"kind": "vault:conversation",
                          "text": "用户说：权限在这里 " + FAKE_GH,
                          "score": 0.9, "source": "user_said"}])]
    merged = merge_recall(groups, query="权限", limit=3)
    assert merged and FAKE_GH not in merged[0]["text"], merged
    assert "[REDACTED_GITHUB_TOKEN]" in merged[0]["text"]

    root = Path(tempfile.mkdtemp(prefix="laap-redact-"))
    try:
        engine = DynamicsEngine(root / "dynamics.json")
        cyc = engine.cycle(text="继续改权限", role="user", salience=0.7,
                           memory_items=[{"node_id": "n1",
                                          "text": "用户说：这是我的 token " + FAKE_GHPAT,
                                          "score": 0.95, "verified": False}])
        assert FAKE_GHPAT not in json.dumps(cyc, ensure_ascii=False)
        assert any("[REDACTED_GITHUB_PAT]" in item["text"] for item in cyc["broadcast"])
        assert FAKE_GHPAT not in json.dumps(engine.summary(), ensure_ascii=False)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "redact-test"],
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


def test_stream_frames_redact():
    state = Path(tempfile.mkdtemp(prefix="laap-redact-sidecar-"))
    try:
        out, code, err = _run_session(state, [
            {"id": 1, "op": "perceive", "params": {"text": "记住这个 " + FAKE_GH,
                                                   "role": "user"}},
            {"id": 2, "op": "stream", "params": {"limit": 20}},
            {"id": 3, "op": "state"},
            {"id": 4, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in out:
            assert item.get("ok") is True, item
        blob = json.dumps(out[1]["data"]["frames"], ensure_ascii=False)
        assert FAKE_GH not in blob, "stream frames leaked token"
        assert "[REDACTED_GITHUB_TOKEN]" in blob
        state_blob = json.dumps(out[2]["data"].get("working_memory"), ensure_ascii=False)
        assert FAKE_GH not in state_blob, "working memory leaked token"
        # on-disk state files must not contain the token either
        for path in (state / "stream" / "frames.jsonl",
                     state / "lifeform.json",
                     state / "dynamics.json"):
            if path.exists():
                assert FAKE_GH not in path.read_text(encoding="utf-8"), path
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_redaction_patterns()
    print("test_redaction_patterns PASS")
    test_recall_and_dynamics_redact()
    print("test_recall_and_dynamics_redact PASS")
    test_stream_frames_redact()
    print("test_stream_frames_redact PASS")
    print("test_redaction PASS")


if __name__ == "__main__":
    main()
