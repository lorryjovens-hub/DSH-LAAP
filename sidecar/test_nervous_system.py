#!/usr/bin/env python3
"""Cognitive nervous system graph: activity-based loop, traces, reflex, sidecar wiring."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_nervous_system import STAGES, NervousSystem  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def test_graph_traces_reflex_and_persistence():
    root = Path(tempfile.mkdtemp(prefix="laap-ns-"))
    try:
        ns = NervousSystem(root / "nervous_system.json")
        summary = ns.summary()
        assert summary["schema"] == "laap.ns.v1"
        assert summary["kernels"] == 8 and summary["loop_total"] == 10
        assert summary["loop_ok"] == 0  # declaration alone is not activity
        assert all(stage["edges"] for stage in summary["stages"]), "every stage needs edges"
        assert summary["nodes"] >= 20
        result = ns.chain("perceive_user", detail="用户说你好")
        assert result["ok"] and result["trace_id"] and result["fired"]
        events = ns.trace(result["trace_id"])
        assert [event["edge"] for event in events] == result["fired"]
        summary = ns.summary()
        stage_names = {stage["stage"]: stage["status"] for stage in summary["stages"]}
        assert stage_names["感知"] == "active"
        assert stage_names["需求/目标"] == "active"
        assert stage_names["工作空间"] == "active"
        assert summary["loop_ok"] >= 3
        # unknown chain/edge must surface as dead letter, not silently disappear
        bad = ns.chain("no-such-chain", detail="test")
        assert bad["ok"] is False
        assert ns.summary()["dead_letters"] >= 1
        assert ns.fire("no.such.edge", detail="x") is None
        assert ns.summary()["dead_letters"] >= 2
        # reflex arc is fast and counted
        reflex = ns.reflex("nociception_inhibit", detail="工具失败")
        assert reflex["ok"] and reflex["action"] == "inhibit_until_recovery"
        assert ns.summary()["reflexes"]["nociception_inhibit"] == 1
        # persistence reload preserves activity/trace state
        summary = ns.summary()
        reloaded = NervousSystem(root / "nervous_system.json")
        rsummary = reloaded.summary()
        assert rsummary["loop_ok"] == summary["loop_ok"], (rsummary["loop_ok"], summary["loop_ok"])
        assert rsummary["reflexes"]["nociception_inhibit"] == 1
        assert rsummary["dead_letters"] >= 2
        assert rsummary["traces"] >= 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_all_ten_stages_can_be_activated_by_chains():
    root = Path(tempfile.mkdtemp(prefix="laap-ns-all-"))
    try:
        ns = NervousSystem(root / "nervous_system.json")
        for name in ("self_modify", "infer", "perceive_user", "recall", "commit",
                     "action_feedback", "reflect", "remember"):
            assert ns.chain(name, detail=name)["ok"], name
        stages = ns.stages()
        active = [stage["stage"] for stage in stages if stage["status"] == "active"]
        assert active == STAGES, (active, STAGES)
        assert ns.summary()["loop_ok"] == 10
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "ns-test"],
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


def test_sidecar_wires_real_operations_into_loop():
    state = Path(tempfile.mkdtemp(prefix="laap-ns-sidecar-"))
    try:
        out, code, err = _run_session(state, [
            {"id": 1, "op": "self_packet"},
            {"id": 2, "op": "perceive", "params": {"text": "测试神经系统回路", "role": "user"}},
            {"id": 3, "op": "recall", "params": {"query": "神经", "limit": 3}},
            {"id": 4, "op": "commit", "params": {"drive": "freedom", "summary": "验证神经回路"}},
            {"id": 5, "op": "tool_verify", "params": {"tool": "file.write", "ok": True,
                                                      "args": {}, "output": "ok"}},
            {"id": 6, "op": "reflect", "params": {"output": "完成神经系统接线测试",
                                                  "success": True, "connection": True}},
            {"id": 7, "op": "remember", "params": {"text": "神经系统测试记忆", "kind": "episode"}},
            {"id": 8, "op": "nervous_system", "params": {"action": "reflex",
                                                         "name": "nociception_inhibit",
                                                         "detail": "演练"}},
            {"id": 9, "op": "nervous_system", "params": {"action": "summary"}},
            {"id": 10, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in out:
            assert item.get("ok") is True, item
        ns = out[8]["data"]["nervous_system"]
        assert ns["loop_ok"] == ns["loop_total"] == 10, [(s["stage"], s["status"]) for s in ns["stages"]]
        assert ns["edges_active"] >= 15
        assert ns["traces"] >= 7
        assert ns["reflexes"].get("nociception_inhibit") == 1
        # state reflects same activity graph
        st = out[8]["data"]["state"]
        assert st["nervous_system"]["loop_ok"] == 10
        assert "认知神经系统" in (st["nervous_system"] or {}).get("line", "")
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_graph_traces_reflex_and_persistence()
    print("test_graph_traces_reflex_and_persistence PASS")
    test_all_ten_stages_can_be_activated_by_chains()
    print("test_all_ten_stages_can_be_activated_by_chains PASS")
    test_sidecar_wires_real_operations_into_loop()
    print("test_sidecar_wires_real_operations_into_loop PASS")
    print("test_nervous_system PASS")


if __name__ == "__main__":
    main()
