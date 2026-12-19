#!/usr/bin/env python3
"""Agency engine: self-chosen goals, bounded self-adoption, commitment closure, expiry."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_agency import AgencyEngine, independent_success  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def test_goal_generation_decision_and_lifecycle():
    root = Path(tempfile.mkdtemp(prefix="laap-agency-"))
    try:
        engine = AgencyEngine(root / "agency.json")
        now = 1_800_000_000.0
        goal = engine.consider(
            need_deficits={"autonomy": 0.7, "growth": 0.2, "certainty": 0.2},
            conflicts=[{"id": "bel-1"}], open_commitments=[], now=now)
        assert goal and goal["status"] == "proposed", goal
        assert goal["kind"] == "self_audit" and goal["risk"] == "internal"
        summary = engine.summary(now=now)
        assert summary["decisions"] == 1
        assert summary["recent_decisions"][0]["alternatives"], summary["recent_decisions"]
        assert "自主提案" in summary["line"]
        # repeated consideration reuses the existing one (no spam)
        again = engine.consider(need_deficits={"autonomy": 0.7}, conflicts=[{"id": "bel-1"}],
                                now=now + 10)
        assert again["id"] == goal["id"]
        assert engine.summary(now=now)["decisions"] == 1
        # adoption gates
        assert engine.should_self_adopt(goal, need_deficits={"autonomy": 0.7},
                                        open_commitments=[], now=now) is True
        assert engine.should_self_adopt(goal, need_deficits={"autonomy": 0.1},
                                        open_commitments=[], now=now) is False
        assert engine.should_self_adopt(
            goal, need_deficits={"autonomy": 0.7},
            open_commitments=[{"drive": "freedom", "status": "open"}], now=now) is False
        adopted = engine.adopt(goal["id"], commitment_id="cm-1", due=now + 100, now=now)
        assert adopted["status"] == "active" and adopted["commitment_id"] == "cm-1"
        assert engine.should_self_adopt(goal, need_deficits={"autonomy": 0.7},
                                        open_commitments=[], now=now) is False
        active_line = engine.summary(now=now)["line"]
        assert "自己推进" in active_line and "cm-1" in active_line
        # commitment closure updates goal
        linked = engine.on_commitment_closed(
            "cm-1", "done", "完成",
            evidence={"level": "independent", "detail": "unit test evidence"})
        assert linked and linked["status"] == "done"
        assert linked["verification"]["level"] == "independent"
        assert engine.summary(now=now)["counts"].get("done") == 1
        # cooldown prevents immediate second adoption; after 7h allowed; expiry reviewed
        second = engine.consider(need_deficits={"autonomy": 0.7, "growth": 0.4},
                                 conflicts=[], open_commitments=[], now=now + 3600)
        assert second["status"] == "proposed"
        assert engine.should_self_adopt(second, need_deficits={"autonomy": 0.7},
                                        open_commitments=[], now=now + 3600) is False
        later = now + 7 * 3600
        assert engine.should_self_adopt(second, need_deficits={"autonomy": 0.7},
                                        open_commitments=[], now=later) is True
        engine.adopt(second["id"], commitment_id="cm-2", due=later + 100, now=later)
        expired = engine.review(now=later + 101)
        assert expired and expired[0]["id"] == second["id"]
        assert engine.summary(now=later + 101)["counts"].get("expired") == 1
        # veto works on a fresh goal after expiry
        third = engine.consider(need_deficits={"autonomy": 0.7}, conflicts=[],
                                open_commitments=[], now=later + 8 * 3600)
        assert third and third["id"] != second["id"]
        vetoed = engine.veto(third["id"], "用户说先别做", now=later + 8 * 3600)
        assert vetoed["status"] == "vetoed"
        # persistence
        reloaded = AgencyEngine(root / "agency.json")
        assert reloaded.summary(now=later + 8 * 3600)["goals"] == 3
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "agency-test"],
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


def test_sidecar_self_adoption_and_completion():
    state = Path(tempfile.mkdtemp(prefix="laap-agency-sidecar-"))
    try:
        first, code, err = _run_session(state, [
            {"id": 1, "op": "advance", "params": {"hours": 72}},
            {"id": 2, "op": "agency", "params": {"action": "tick"}},
            {"id": 3, "op": "state"},
            {"id": 4, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in first:
            assert item.get("ok") is True, item
        agency = first[2]["data"]["agency"]
        assert agency["current"], agency
        assert agency["current"]["status"] == "active", agency["current"]
        assert "自己推进" in agency["line"]
        commitment_id = agency["current"].get("commitment_id")
        assert commitment_id, agency["current"]
        # second session: close the linked commitment -> goal done
        second, code2, err2 = _run_session(state, [
            {"id": 1, "op": "close", "params": {"id": commitment_id, "outcome": "done",
                                                "note": "完成自主目标"}},
            {"id": 2, "op": "state"},
            {"id": 3, "op": "agency"},
            {"id": 4, "op": "shutdown"},
        ])
        assert code2 == 0, err2
        for item in second:
            assert item.get("ok") is True, item
        agency2 = second[2]["data"]["agency"]
        assert (agency2["counts"].get("done", 0)
                + agency2["counts"].get("done_unverified", 0)) >= 1, agency2
        st = second[1]["data"]
        assert "自己推进" not in st["agency"]["line"]
    finally:
        shutil.rmtree(state, ignore_errors=True)


def test_evidence_levels():
    root = Path(tempfile.mkdtemp(prefix="laap-agency-evidence-"))
    try:
        engine = AgencyEngine(root / "agency.json")
        now = 1_800_000_000.0
        goal = engine.consider(need_deficits={"autonomy": 0.8}, conflicts=[],
                               open_commitments=[], now=now)
        engine.adopt(goal["id"], commitment_id="cm-weak", due=now + 100, now=now)
        weak = engine.on_commitment_closed("cm-weak", "done", "我说完成了")
        assert weak and weak["status"] == "done_unverified", weak
        assert weak["verification"]["level"] == "self_report"
        later = now + 7 * 3600
        second = engine.consider(need_deficits={"autonomy": 0.8}, conflicts=[],
                                 open_commitments=[], now=later)
        engine.adopt(second["id"], commitment_id="cm-strong", due=later + 100, now=later)
        strong = engine.on_commitment_closed(
            "cm-strong", "done", "工具独立核验",
            evidence={"level": "independent", "detail": "action.result independent"})
        assert strong and strong["status"] == "done"
        assert strong["verification"]["level"] == "independent"
        assert engine.summary(now=later + 1)["counts"].get("done_unverified") == 1
        # an independent failure must never count as goal evidence
        assert independent_success({"independent": True, "success": False}) is False
        assert independent_success({"independent": True, "success": True}) is True
        assert independent_success({"independent": False, "success": True}) is False
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_sidecar_independent_evidence_self_audit():
    state = Path(tempfile.mkdtemp(prefix="laap-agency-evidence-sidecar-"))
    try:
        first, code, err = _run_session(state, [
            {"id": 1, "op": "remember", "params": {"text": "用户生日是1月1日", "kind": "fact",
                                                  "subject": "用户", "predicate": "生日",
                                                  "object": "1月1日", "source": "user_said"}},
            {"id": 2, "op": "beliefs", "params": {"action": "assert", "subject": "用户",
                                                  "predicate": "生日", "object": "2月2日",
                                                  "source": "self_inferred"}},
            {"id": 3, "op": "advance", "params": {"hours": 72}},
            {"id": 4, "op": "agency", "params": {"action": "tick"}},
            {"id": 5, "op": "state"},
            {"id": 6, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in first:
            assert item.get("ok") is True, item
        agency = first[4]["data"]["agency"]
        current = agency["current"]
        assert current and current["status"] == "active", agency
        assert current["kind"] == "self_audit", current
        cid = current["commitment_id"]
        assert cid
        second, code2, err2 = _run_session(state, [
            {"id": 1, "op": "beliefs", "params": {"action": "retract", "subject": "用户",
                                                  "predicate": "生日", "object": "2月2日",
                                                  "reason": "弱来源冲突已撤回"}},
            {"id": 2, "op": "close", "params": {"id": cid, "outcome": "done",
                                                "note": "核对并撤回弱来源冲突"}},
            {"id": 3, "op": "state"},
            {"id": 4, "op": "shutdown"},
        ])
        assert code2 == 0, err2
        for item in second:
            assert item.get("ok") is True, item
        data = json.loads((state / "agency.json").read_text(encoding="utf-8"))
        goal = next(g for g in data["goals"] if g.get("commitment_id") == cid)
        assert goal["status"] == "done", goal
        assert goal["verification"]["level"] == "independent", goal
        assert "conflicts 1->0" in goal["verification"]["detail"]
        assert second[2]["data"]["beliefs"]["conflict"] == 0
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_goal_generation_decision_and_lifecycle()
    print("test_goal_generation_decision_and_lifecycle PASS")
    test_sidecar_self_adoption_and_completion()
    print("test_sidecar_self_adoption_and_completion PASS")
    test_evidence_levels()
    print("test_evidence_levels PASS")
    test_sidecar_independent_evidence_self_audit()
    print("test_sidecar_independent_evidence_self_audit PASS")
    print("test_agency PASS")


if __name__ == "__main__":
    main()
