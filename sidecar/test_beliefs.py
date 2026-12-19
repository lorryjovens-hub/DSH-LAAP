#!/usr/bin/env python3
"""Belief revision: source authority, functional predicates, temporal validity, conflicts."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_beliefs import BeliefStore  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def test_belief_revision_and_temporal_validity():
    root = Path(tempfile.mkdtemp(prefix="laap-beliefs-"))
    try:
        store = BeliefStore(root / "beliefs.json")
        t0 = 1_800_000_000.0
        first = store.assert_fact("用户", "昵称", "阿澈", source="user_said", at=t0)
        assert first["action"] == "added" and first["belief"]["status"] == "active"
        same = store.assert_fact("用户", "昵称", "阿澈", source="tool_verified", at=t0 + 1)
        assert same["action"] == "strengthened"
        assert same["belief"]["authority"] == 4  # user_said higher, not downgraded
        assert same["belief"]["evidence_count"] == 2
        newer = store.assert_fact("用户", "昵称", "大飞鱼", source="user_said", at=t0 + 10)
        assert newer["action"] == "superseded", newer
        old_id = first["belief"]["id"]
        assert newer["belief"]["supersedes"] == [old_id]
        old = next(b for b in store.beliefs if b["id"] == old_id)
        assert old["status"] == "superseded" and old["valid_until"] == t0 + 10
        # temporal query: at t0 old nickname is valid, at t0+20 new one is
        assert [b["object"] for b in store.as_of(t0 + 5)] == ["阿澈"]
        assert [b["object"] for b in store.as_of(t0 + 20)] == ["大飞鱼"]
        assert [b["object"] for b in store.active("用户", "昵称")] == ["大飞鱼"]
        # lower-authority conflicting claim must not overwrite the user's statement
        weak = store.assert_fact("用户", "生日", "1月1日", source="user_said", at=t0 + 30)
        assert weak["action"] == "added"
        conflict = store.assert_fact("用户", "生日", "2月2日", source="self_inferred", at=t0 + 31)
        assert conflict["action"] == "conflict_kept_old", conflict
        assert conflict["belief"]["status"] == "conflict"
        assert [b["object"] for b in store.active("用户", "生日")] == ["1月1日"]
        assert len(store.unresolved_conflicts()) == 1
        # equal/higher authority newer claim supersedes the old one
        fix = store.assert_fact("用户", "生日", "3月3日", source="user_said", at=t0 + 40)
        assert fix["action"] == "superseded"
        assert [b["object"] for b in store.active("用户", "生日")] == ["3月3日"]
        # non-functional predicate: multiple objects coexist
        a = store.assert_fact("用户", "喜欢", "猫", source="user_said", at=t0 + 50)
        b = store.assert_fact("用户", "喜欢", "狗", source="user_said", at=t0 + 51)
        assert a["action"] == "added" and b["action"] == "added"
        assert sorted(x["object"] for x in store.active("用户", "喜欢")) == sorted(["猫", "狗"])
        # retraction closes validity interval
        retract = store.retract(subject="用户", predicate="喜欢", object_="猫",
                                reason="用户说养不了", at=t0 + 60)
        assert retract["action"] == "retracted"
        assert sorted(x["object"] for x in store.active("用户", "喜欢")) == ["狗"]
        assert store.as_of(t0 + 55)  # historical query still sees the old state
        summary = store.summary()
        assert summary["schema"] == "laap.beliefs.v1" and summary["active"] >= 3
        assert "信念" in summary["line"]
        reloaded = BeliefStore(root / "beliefs.json")
        assert reloaded.summary()["active"] == summary["active"]
        assert len(reloaded.unresolved_conflicts()) == len(store.unresolved_conflicts())
        # redaction in stored content
        secret = store.assert_fact("用户", "token", "ghp_" + "Q" * 30, source="user_said")
        assert "ghp_" not in json.dumps(secret, ensure_ascii=False)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "belief-test"],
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


def test_sidecar_beliefs_and_remember_conflict():
    state = Path(tempfile.mkdtemp(prefix="laap-beliefs-sidecar-"))
    try:
        out, code, err = _run_session(state, [
            {"id": 1, "op": "remember", "params": {"text": "用户昵称是阿澈", "kind": "fact",
                                                  "subject": "用户", "predicate": "昵称",
                                                  "object": "阿澈", "source": "user_said"}},
            {"id": 2, "op": "beliefs", "params": {"action": "assert", "subject": "用户",
                                                  "predicate": "昵称", "object": "大飞鱼",
                                                  "source": "user_said"}},
            {"id": 3, "op": "beliefs", "params": {"action": "assert", "subject": "用户",
                                                  "predicate": "生日", "object": "1月1日",
                                                  "source": "user_said"}},
            {"id": 4, "op": "remember", "params": {"text": "用户生日是2月2日", "kind": "fact",
                                                  "subject": "用户", "predicate": "生日",
                                                  "object": "2月2日"}},
            {"id": 5, "op": "state"},
            {"id": 6, "op": "beliefs", "params": {"action": "conflicts"}},
            {"id": 7, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in out:
            assert item.get("ok") is True, item
        assert out[1]["data"]["result"]["action"] == "superseded", out[1]["data"]
        st = out[4]["data"]
        beliefs = st["beliefs"]
        assert beliefs["active"] >= 2, beliefs
        assert beliefs["conflict"] >= 1, beliefs
        assert "信念" in beliefs["line"]
        assert any(item.get("subject") == "用户" and item.get("predicate") == "生日"
                   for item in beliefs["conflicts"]), beliefs
        conflicts = out[5]["data"]["result"]
        assert conflicts and conflicts[0]["status"] == "conflict"
        # lower-authority remember should not overwrite the user's birthday
        assert out[4]["data"]["beliefs"]["active"] >= 2
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_belief_revision_and_temporal_validity()
    print("test_belief_revision_and_temporal_validity PASS")
    test_sidecar_beliefs_and_remember_conflict()
    print("test_sidecar_beliefs_and_remember_conflict PASS")
    print("test_beliefs PASS")


if __name__ == "__main__":
    main()
