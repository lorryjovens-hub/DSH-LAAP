#!/usr/bin/env python3
"""L1 protocol test for laap_sidecar.py — spawns the sidecar and drives it."""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent
LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)
STATE_DIR = Path("/tmp/laap-sidecar-test-state")
CLIENT_ROOT = Path("/root/workspace/laap-client-core")


def run_session(requests):
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT), "--state-dir", str(STATE_DIR)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out = []
    for req in requests:
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        out.append(json.loads(line))
    proc.stdin.close()
    code = proc.wait(timeout=15)
    err = proc.stderr.read()
    return out, code, err


def main():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    for f in STATE_DIR.glob("*.json"):
        f.unlink()

    reqs = [
        {"id": 1, "op": "ping"},
        {"id": 2, "op": "state"},
        {"id": 3, "op": "perceive", "params": {"text": "你好，LAAP，帮我写个周报", "role": "user"}},
        {"id": 4, "op": "perceive", "params": {"text": "谢谢，做得不错", "role": "user"}},
        {"id": 5, "op": "recall", "params": {"query": "周报", "limit": 3}},
        {"id": 6, "op": "remember", "params": {"text": "用户叫大飞鱼", "kind": "fact", "subject": "用户", "predicate": "昵称", "object": "大飞鱼"}},
        {"id": 7, "op": "reflect", "params": {"output": "完成周报", "success": True, "connection": True}},
        {"id": 8, "op": "state"},
        {"id": 9, "op": "vault", "params": {"action": "stats"}},
        {"id": 10, "op": "vault", "params": {"action": "search", "query": "周报"}},
        {"id": 11, "op": "shutdown"},
    ]
    out, code, err = run_session(reqs)
    assert code == 0, f"exit {code}\n{err}"
    for item in out:
        assert item.get("ok") is True, item
    first_state = out[1]["data"]
    assert first_state["name"], first_state
    assert len(first_state["needs"]) == 5, first_state["needs"]
    perceive = out[2]["data"]
    assert perceive["turns"] == 1, perceive["turns"]
    assert perceive["memory"]["episodic"] >= 1, perceive["memory"]
    recall = out[4]["data"]
    assert recall["results"], recall
    final = out[7]["data"]
    assert final["turns"] == 2, final["turns"]
    assert final["self"]["actions"] >= 1, final["self"]
    vault_stats = out[8]["data"]
    assert vault_stats["vault"]["available"], vault_stats
    assert vault_stats["vault"]["entries"] >= 2, vault_stats
    assert out[9]["data"]["results"], "vault search returned nothing"

    # second boot: continuity must resume from disk
    out2, code2, err2 = run_session([{"id": 1, "op": "state"}, {"id": 2, "op": "shutdown"}])
    assert code2 == 0, err2
    resumed = out2[0]["data"]
    assert resumed["turns"] == 2, f"turns did not resume: {resumed['turns']}"
    assert resumed["memory"]["episodic"] >= 2, resumed["memory"]
    assert resumed["continuity"] == final["continuity"], "continuity mismatch"

    print("L1 sidecar protocol: PASS")
    print("  turns:", final["turns"], "| needs:", final["needs"])
    print("  emotion:", final["emotion"], "| attention:", final["attention"])
    print("  memory:", final["memory"])
    print("  recall:", [r["kind"] for r in recall["results"]])
    print("  resumed turns:", resumed["turns"], "| continuous:", resumed["continuity"][:18])
    print("  vault:", vault_stats["vault"], "| search hits:", len(out[9]["data"]["results"]))


if __name__ == "__main__":
    main()
