#!/usr/bin/env python3
"""Cognitive dynamics: gains, attractor competition, attention cycle, sidecar wiring."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_dynamics import (DynamicsEngine, compete, neuromodulatory_gains)  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def test_neuromodulatory_gains():
    base = neuromodulatory_gains(need_deficits={"autonomy": 0.1}, arousal=0.2,
                                 valence=0.0, nociception=0.0, prediction_error=0.0)
    high = neuromodulatory_gains(need_deficits={"autonomy": 0.9, "relatedness": 0.8},
                                 arousal=0.9, valence=0.6, nociception=0.9,
                                 prediction_error=0.8)
    for name in ("norepinephrine", "dopamine", "serotonin", "oxytocin"):
        assert 0.5 <= base[name] <= 2.0 and 0.5 <= high[name] <= 2.0
    assert high["norepinephrine"] > base["norepinephrine"]
    assert high["serotonin"] > base["serotonin"]
    assert high["dopamine"] > base["dopamine"]
    assert high["oxytocin"] > base["oxytocin"]
    assert base["note"].startswith("interpretable")
    assert base["inputs"]["need_deficits"]["autonomy"] == 0.1
    # negative valence raises caution but not social gain from valence
    neg = neuromodulatory_gains(need_deficits={}, arousal=0.5, valence=-0.8)
    pos = neuromodulatory_gains(need_deficits={}, arousal=0.5, valence=0.8)
    assert neg["serotonin"] >= pos["serotonin"]
    assert pos["oxytocin"] >= neg["oxytocin"]


def test_competition_capacity_dedup_and_attention():
    gains = neuromodulatory_gains(need_deficits={"autonomy": 0.5}, arousal=0.5)
    candidates = [
        {"id": "a", "kind": "memory", "text": "记忆A", "base": 0.9, "verified": True},
        {"id": "b", "kind": "need", "text": "需求B", "base": 0.7},
        {"id": "c", "kind": "perception", "text": "感知C", "base": 0.5},
        {"id": "d", "kind": "commitment", "text": "承诺D", "base": 0.6},
        {"id": "e", "kind": "body", "text": "身体E", "base": 0.8},
        {"id": "a", "kind": "memory", "text": "重复A", "base": 0.1},
        {"id": "f", "kind": "need", "text": "低分F", "base": 0.05},
    ]
    broadcast = compete(candidates, gains, capacity=4)
    assert len(broadcast) == 4
    ids = [item["id"] for item in broadcast]
    assert len(ids) == len(set(ids)) and "a" in ids
    assert broadcast == sorted(broadcast, key=lambda item: -item["attention"])
    total_attention = sum(item["attention"] for item in broadcast)
    assert 0.5 <= total_attention <= 1.0001, total_attention
    assert all(0 < item["attention"] <= 1 for item in broadcast)
    assert all(item["kind"] in ("memory", "need", "perception", "commitment", "body")
               for item in broadcast)
    assert compete([], gains) == []


def test_cycle_modes_and_persistence():
    root = Path(tempfile.mkdtemp(prefix="laap-dyn-"))
    try:
        engine = DynamicsEngine(root / "dynamics.json")
        now = 1_800_000_000.0
        # body nociception dominates -> recovery mode
        body = {"nociception_recent": [{"intensity": 0.95, "note": "permission denied"}]}
        cyc = engine.cycle(text="继续做", role="user", salience=0.6,
                           need_deficits={"autonomy": 0.7}, body=body,
                           affect={"valence": -0.4, "arousal": 0.8}, now=now)
        assert cyc["focus"]["kind"] == "body", cyc["focus"]
        assert cyc["mode"] == "recover_or_verify"
        assert cyc["gains"]["inputs"]["nociception"] == 0.95
        assert len(cyc["broadcast"]) <= 4
        # a strongly relevant memory beats the plain perception candidate
        cyc2 = engine.cycle(text="项目", role="user", salience=0.5,
                            need_deficits={"growth": 0.4},
                            memory_items=[{"node_id": "n1", "text": "周报模板在项目A",
                                           "score": 0.95, "verified": True,
                                           "source": "user_said"}],
                            now=now + 1)
        assert cyc2["focus"]["kind"] == "memory", cyc2["focus"]
        assert cyc2["mode"] == "recall_grounded"
        assert cyc2["confidence"] > 0
        # commitment candidate wins follow_through
        cyc3 = engine.cycle(text="", role="tool", salience=0.3,
                            workspace_candidates=[{"id": "commit:1", "kind": "commitment",
                                                   "text": "我说过还没做：写周报",
                                                   "base": 0.95, "why": "承诺未兑现"}],
                            now=now + 2)
        assert cyc3["focus"]["kind"] == "commitment"
        assert cyc3["mode"] == "follow_through"
        # need candidate wins need-directed mode
        cyc4 = engine.cycle(text="", role="tool", salience=0.3,
                            workspace_candidates=[{"id": "need:autonomy", "kind": "need",
                                                   "text": "autonomy 缺 0.70",
                                                   "base": 0.95, "why": "需求被剥夺"}],
                            now=now + 3)
        assert cyc4["focus"]["kind"] == "need" and cyc4["mode"] == "need_directed"
        summary = engine.summary()
        assert summary["cycle_count"] == 4
        assert summary["history_count"] == 4
        assert "注意" in summary["line"] and summary["last_cycle"]["mode"] == "need_directed"
        reloaded = DynamicsEngine(root / "dynamics.json")
        assert reloaded.summary()["cycle_count"] == 4
        assert reloaded.last_cycle["cycle_id"] == cyc4["cycle_id"]
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "dynamics-test"],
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


def test_sidecar_perceive_runs_dynamics_cycle():
    state = Path(tempfile.mkdtemp(prefix="laap-dyn-sidecar-"))
    try:
        out, code, err = _run_session(state, [
            {"id": 1, "op": "perceive", "params": {"text": "测试认知动力学注意竞争", "role": "user"}},
            {"id": 2, "op": "state"},
            {"id": 3, "op": "stream", "params": {"limit": 10}},
            {"id": 4, "op": "dynamics", "params": {"action": "cycle", "text": "再跑一轮"}},
            {"id": 5, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in out:
            assert item.get("ok") is True, item
        st = out[1]["data"]
        dyn = st.get("dynamics") or {}
        assert dyn["available"] and dyn["cycle_count"] >= 1, dyn
        last = dyn["last_cycle"]
        assert last and last["focus"] and last["mode"], last
        assert last["broadcast"] and last["confidence"] > 0
        kinds = [frame["kind"] for frame in out[2]["data"]["frames"]]
        assert "dynamics.cycle" in kinds, kinds
        cycle = out[3]["data"]["cycle"]
        assert cycle and cycle["cycle_id"]
        assert out[3]["data"]["dynamics"]["cycle_count"] >= 2
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_neuromodulatory_gains()
    print("test_neuromodulatory_gains PASS")
    test_competition_capacity_dedup_and_attention()
    print("test_competition_capacity_dedup_and_attention PASS")
    test_cycle_modes_and_persistence()
    print("test_cycle_modes_and_persistence PASS")
    test_sidecar_perceive_runs_dynamics_cycle()
    print("test_sidecar_perceive_runs_dynamics_cycle PASS")
    print("test_dynamics PASS")


if __name__ == "__main__":
    main()
