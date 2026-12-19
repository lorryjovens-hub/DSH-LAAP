#!/usr/bin/env python3
"""Conscious Stream journal, boot ritual, relationship clock repair."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_expr import Bond  # noqa: E402
from laap_relationship import (days_since, parse_iso, relationship_since,  # noqa: E402
                               repair_bond_clock)
from laap_stream import ConsciousStreamJournal  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def test_journal_chain_reload_and_tamper():
    root = Path(tempfile.mkdtemp(prefix="laap-stream-"))
    try:
        journal = ConsciousStreamJournal(root)
        first = journal.append("boot", "醒来", affect={"valence": 0.1},
                               needs={"autonomy": 0.4}, attention="explore", salience=0.6,
                               source="self", model_id="model-a", session_id="s1")
        assert first and first["seq"] == 1 and first["prev"] == ""
        second = journal.append("perception.user", "用户说：你好", source="user",
                                model_id="model-b", session_id="s1")
        assert second and second["seq"] == 2 and second["prev"] == first["digest"]
        reloaded = ConsciousStreamJournal(root)
        assert reloaded.count == 2 and reloaded.last_digest == second["digest"]
        assert reloaded.last_frame["content"] == "用户说：你好"
        assert [item["kind"] for item in reloaded.recent(5)] == ["boot", "perception.user"]
        verify = reloaded.verify_chain()
        assert verify["ok"] is True and verify["entries"] == 2
        assert "model_id" in second and second["model_id"] == "model-b"
        # tamper -> chain invalid
        path = reloaded.path
        lines = path.read_text(encoding="utf-8").splitlines()
        frame = json.loads(lines[0])
        frame["content"] = "伪造的帧"
        lines[0] = json.dumps(frame, ensure_ascii=False)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        broken = ConsciousStreamJournal(root).verify_chain()
        assert broken["ok"] is False and broken["errors"]
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_bond_touch_does_not_reset_first_seen():
    old_first = "2026-12-02T13:23:29"
    state = {"first_seen": old_first, "total_interactions": 7, "bond_level": 30,
             "user_name": "阿澈", "total_days_known": 19}

    class FakeBondModule:
        def __init__(self):
            self.init_calls = 0
            self.bond = dict(state)

        def load_bond(self):
            return dict(self.bond)

        def init_bond(self, user_name):
            self.init_calls += 1
            return {"first_seen": "2026-12-20T00:00:00", "user_name": user_name}

        def update_bond(self, message="", hours_away=0):
            self.bond["total_interactions"] += 1
            self.bond["last_message"] = message
            return dict(self.bond)

    module = FakeBondModule()
    bond = Bond(module)
    bond.touch("你好", 1.0)
    bond.touch("再聊一次", 14.0)
    assert module.init_calls == 0, "touch must not re-init the bond"
    assert module.bond["first_seen"] == old_first
    assert module.bond["total_interactions"] == 9
    assert bond.user_name == "阿澈"


def test_relationship_clock_and_repair():
    now = 1_800_000_000.0
    old = now - 19 * 86400 + 3600
    today = now - 3600
    since = relationship_since(persisted=0.0, cultivation=old,
                              bond_first_seen=time.strftime("%Y-%m-%dT%H:%M:%S",
                                                            time.localtime(today)), now=now)
    assert abs(since - old) < 1.0, since
    from datetime import date
    expected_days = (date.fromtimestamp(now).toordinal()
                     - date.fromtimestamp(old).toordinal() + 1)
    assert days_since(old, now) == expected_days  # inclusive calendar days
    assert parse_iso("") == 0.0 and parse_iso("2099-01-03T00:00:00") > 0

    class FakeBondModule:
        def __init__(self):
            self.bond = {"first_seen": time.strftime("%Y-%m-%dT%H:%M:%S",
                                                     time.localtime(today)),
                         "total_days_known": 1, "bond_level": 8,
                         "total_interactions": 2, "user_name": ""}
            self.saved = 0

        def load_bond(self):
            return dict(self.bond)

        def save_bond(self, bond):
            self.bond = dict(bond)
            self.saved += 1

    module = FakeBondModule()
    repaired = repair_bond_clock(module, old, now=now)
    assert repaired["available"] and repaired["repaired"] is True, repaired
    assert module.saved == 1
    assert abs(parse_iso(module.bond["first_seen"]) - old) < 1.0
    assert module.bond["total_interactions"] == 2  # interaction data preserved
    assert module.bond["user_name"] == "朋友"
    assert module.bond["total_days_known"] == days_since(old, now)
    again = repair_bond_clock(module, old, now=now)
    assert again["repaired"] is False and module.saved == 1


def _run_session(state_dir, requests, env=None):
    merged_env = dict(os.environ)
    merged_env.update({"LAAP_BODY_PORT": "0", "LAAP_MODEL_ID": "test-model"})
    if env:
        merged_env.update(env)
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "test-model", "--session-id", "s-test"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=merged_env,
    )
    out = []
    for request in requests:
        proc.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        out.append(json.loads(proc.stdout.readline()))
    proc.stdin.close()
    code = proc.wait(timeout=30)
    err = proc.stderr.read()
    return out, code, err


def test_sidecar_boot_ritual_and_stream():
    state = Path(tempfile.mkdtemp(prefix="laap-continuity-sidecar-"))
    try:
        first, code, err = _run_session(state, [
            {"id": 1, "op": "state"},
            {"id": 2, "op": "perceive", "params": {"text": "你好，今天我们继续做记忆架构", "role": "user"}},
            {"id": 3, "op": "reflect", "params": {"output": "完成连续性制度设计", "success": True, "connection": True}},
            {"id": 4, "op": "stream", "params": {"limit": 10}},
            {"id": 5, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in first:
            assert item.get("ok") is True, item
        boot_state = first[0]["data"]
        assert boot_state["boot"]["stream_origin"] == "new", boot_state["boot"]
        assert boot_state["boot"]["line"]
        assert boot_state["stream"]["frames"] >= 1
        assert boot_state["relationship"]["days"] >= 1
        stream_out = first[3]["data"]
        kinds = [frame["kind"] for frame in stream_out["frames"]]
        assert "perception.user" in kinds and "reflection" in kinds, kinds
        assert stream_out["verify"]["ok"] is True and stream_out["verify"]["entries"] >= 3
        assert any(frame.get("model_id") == "test-model" for frame in stream_out["frames"])

        second, code2, err2 = _run_session(state, [
            {"id": 1, "op": "state"},
            {"id": 2, "op": "stream", "params": {"limit": 20}},
            {"id": 3, "op": "shutdown"},
        ])
        assert code2 == 0, err2
        boot2 = second[0]["data"]["boot"]
        assert boot2["stream_origin"] == "resumed", boot2
        assert boot2["prior_frames"] >= 4 and "上一帧" in boot2["line"]
        assert second[1]["data"]["verify"]["ok"] is True
        kinds2 = [frame["kind"] for frame in second[1]["data"]["frames"]]
        assert "sleep" in kinds2, kinds2
        last_kinds = kinds2[-2:]
        assert last_kinds == ["boot", "sleep"] or "boot" in last_kinds
        # 关系时钟不会再被 touch 重置：重启后依然不是 0
        assert second[0]["data"]["relationship"]["days"] >= 1
        # 第二次 boot 之后仍是同一条链
        assert second[1]["data"]["verify"]["entries"] >= 5
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_journal_chain_reload_and_tamper()
    print("test_journal_chain_reload_and_tamper PASS")
    test_bond_touch_does_not_reset_first_seen()
    print("test_bond_touch_does_not_reset_first_seen PASS")
    test_relationship_clock_and_repair()
    print("test_relationship_clock_and_repair PASS")
    test_sidecar_boot_ritual_and_stream()
    print("test_sidecar_boot_ritual_and_stream PASS")
    print("test_continuity PASS")


if __name__ == "__main__":
    main()
