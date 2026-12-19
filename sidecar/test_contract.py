#!/usr/bin/env python3
"""State contract, transition ledger, provenance and state-port tests."""
import copy
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_contract import (  # noqa: E402
    SCHEMA,
    SEGMENTS,
    TransitionLog,
    digest,
    project,
    validate_contract,
    verify_state_dir,
)
from laap_port import export_bundle, import_bundle  # noqa: E402
from laap_provenance import ProvenanceStore, content_hash  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def sample_state():
    return {
        "persona": {"name": "LAAP", "archetype": "deepseek", "origin": "laap-AGI",
                    "born_at": "2026-11", "anchor": "Lorry Jovens / LAAP"},
        "turns": 12,
        "continuity": "abc123",
        "identity": {"anchor": "Lorry Jovens / LAAP", "anchor_fingerprint": "fp-1"},
        "psi": {"needs": {"competence": .5, "relatedness": .7, "growth": .6,
                          "certainty": .8, "autonomy": .1}, "dominant": "autonomy"},
        "core": {"urgencies": {"competence": 0.0, "autonomy": 0.8}},
        "drives": {"commitments": [
            {"id": "c1", "status": "open", "drive": "freedom", "need": "autonomy",
             "summary": "自己选的小任务", "due": 123.0, "created_at": 100.0},
            {"id": "c2", "status": "done", "drive": "order", "need": "certainty",
             "summary": "已完成"},
        ], "pending": {"id": "i1", "drive": "freedom", "action": "想拿主意",
                       "urgency": .8, "created_at": 100.0}},
        "purpose": {"top": "share", "top_drive": .4, "quiet": False},
        "memory": {"episodic": [{"content": "a"}, {"content": "b"}],
                   "facts": [{"subject": "用户", "object": "阿澈"}], "skills": []},
        "memory_ext": {"consolidation_count": 2, "forgotten_count": 3},
        "world": {"entities": 2, "relations": 1, "notes": ["n1", "n2"]},
        "self_model": {"control_boundary": ["文件", "记忆"]},
        "self_view": {"value_violations": []},
    }


def test_project_and_validate():
    state = sample_state()
    contract = project(
        state,
        body={"capabilities": 11, "wiring_count": 12, "success_rate": .99,
              "neuro": {"proprioception": 20}},
        kernels={"wired": 8, "total": 8, "loop_ok": 7, "loop_total": 10},
        provenance={"counts": {"user_said": 2}, "total": 2, "verified": 0},
        vault={"available": True, "entries": 5, "by_type": {"episodic": 5}},
        values=[{"id": "honesty", "weight": .95}],
    )
    assert contract["schema"] == SCHEMA
    assert set(SEGMENTS) <= set(contract)
    assert validate_contract(contract) == [], validate_contract(contract)
    assert contract["identity"]["agent"] == "LAAP"
    assert contract["identity"]["fingerprint"] == "fp-1"
    assert contract["memory"]["episodic"] == 2
    assert contract["memory"]["facts"] == 1
    assert contract["memory"]["consolidation_count"] == 2
    assert contract["memory"]["provenance"]["total"] == 2
    assert contract["world"] == {"entities": 2, "relations": 1, "notes": 2}
    goals = contract["goals"]
    assert goals["dominant"] == "autonomy"
    assert 0 <= goals["needs"]["autonomy"] <= 1
    assert [item["id"] for item in goals["open_commitments"]] == ["c1"]
    assert goals["open_commitments"][0]["due"] == 123.0
    assert goals["pending"]["drive"] == "freedom"
    assert goals["purpose"]["top"] == "share"
    assert contract["body"]["capabilities"] == 11
    assert contract["body"]["attached"] is True
    assert contract["constraints"]["authority"] == "dsh-host"
    assert contract["constraints"]["kernels"]["wired"] == 8
    # 键序不影响摘要
    reordered = {key: contract[key] for key in reversed(list(contract))}
    assert digest(reordered) == digest(contract)
    # 校验能发现缺失与越界
    broken = copy.deepcopy(contract)
    del broken["memory"]
    assert validate_contract(broken)
    broken = copy.deepcopy(contract)
    broken["goals"]["needs"]["autonomy"] = 1.5
    assert validate_contract(broken)


def test_transition_ledger_chain_and_tamper():
    root = Path(tempfile.mkdtemp(prefix="laap-contract-"))
    try:
        log = TransitionLog(root)
        c1 = project(sample_state())
        e1 = log.append(c1, kind="genesis")
        assert e1 and e1["seq"] == 1 and e1["prev"] == ""
        assert log.append(copy.deepcopy(c1)) is None  # 摘要不变不追加
        state2 = sample_state()
        state2["turns"] = 13
        c2 = project(state2)
        e2 = log.append(c2, kind="turn")
        assert e2 and e2["seq"] == 2 and e2["prev"] == e1["digest"]
        assert e2["digest"] == digest(c2)
        verified = log.verify()
        assert verified["ok"] is True, verified
        assert verified["entries"] == 2
        assert log.latest_contract() == c2
        # 重新打开能续上链
        reopened = TransitionLog(root)
        assert reopened.seq == 2 and reopened.last_digest == e2["digest"]
        state3 = sample_state()
        state3["memory"]["episodic"].append({"content": "c"})
        e3 = reopened.append(project(state3), kind="remember")
        assert e3 and e3["seq"] == 3 and e3["prev"] == e2["digest"]
        # 篡改账本后校验失败
        ledger = root / "state" / "transitions.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        bad = json.loads(lines[0])
        bad["digest"] = "0" * 64
        lines[0] = json.dumps(bad, ensure_ascii=False)
        ledger.write_text("\n".join(lines) + "\n", encoding="utf-8")
        broken = reopened.verify()
        assert broken["ok"] is False, broken
        assert broken["errors"]
        assert verify_state_dir(root)["ok"] is False
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_provenance_store():
    root = Path(tempfile.mkdtemp(prefix="laap-prov-"))
    try:
        store = ProvenanceStore(root)
        e1 = store.record("用户说喜欢猫", "user_said")
        assert e1["source"] == "user_said" and e1["verified"] is False
        assert e1["hash"] == content_hash("用户说喜欢猫")
        e2 = store.record("工具核实的事实", "tool_verified", ref="file:hash")
        assert e2["verified"] is True
        store.record("来自未知来源", "not-a-source")
        summary = store.summary()
        assert summary["counts"]["user_said"] == 1, summary
        assert summary["counts"]["tool_verified"] == 1, summary
        assert summary["counts"]["self_inferred"] == 1, summary
        assert summary["total"] == 3 and summary["verified"] == 1
        assert store.lookup("用户说喜欢猫")[0]["source"] == "user_said"
        reopened = ProvenanceStore(root)
        assert reopened.summary()["counts"] == summary["counts"]
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_port_export_import_roundtrip():
    root = Path(tempfile.mkdtemp(prefix="laap-port-"))
    try:
        source = root / "state_src"
        source.mkdir()
        (source / "lifeform.json").write_text(
            json.dumps({"persona": {"name": "LAAP"}, "turns": 1}), encoding="utf-8")
        (source / "memory.vault").write_bytes(b"vault-bytes")
        (source / "body").mkdir()
        (source / "body" / "body.json").write_text('{"ok": true}', encoding="utf-8")
        (source / "ignore.tmp").write_text("skip", encoding="utf-8")
        log = TransitionLog(source)
        log.append(project(sample_state()), kind="genesis")
        out = root / "bundle.tar.gz"
        result = export_bundle(source, out)
        assert result["ok"] and result["files"] == 5, result
        restored = root / "restored"
        imported = import_bundle(out, restored)
        assert imported["ok"] and imported["files"] == 5, imported
        assert imported["verify"]["ok"] is True, imported["verify"]
        for rel in ("lifeform.json", "memory.vault", "body/body.json"):
            assert (restored / rel).read_bytes() == (source / rel).read_bytes()
        assert not (restored / "ignore.tmp").exists()
        with_manifest = out
        # 非空目录默认拒绝覆盖
        try:
            import_bundle(with_manifest, restored)
            raise AssertionError("should refuse non-empty target")
        except FileExistsError:
            pass
        assert import_bundle(with_manifest, restored, force=True)["ok"] is True
        # 路径穿越的包必须被拒绝
        evil = root / "evil.tar.gz"
        data = b"oops"
        manifest = {"schema": "laap.port.v1", "files": [
            {"path": "../evil.txt", "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        ]}
        with tarfile.open(evil, "w:gz") as tar:
            for name, payload in (("manifest.json", json.dumps(manifest).encode()),
                                  ("state/../evil.txt", data)):
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                tar.addfile(info, io.BytesIO(payload))
        try:
            import_bundle(evil, root / "evil-target")
            raise AssertionError("should reject traversal")
        except ValueError:
            pass
    finally:
        shutil.rmtree(root, ignore_errors=True)


def integration():
    state = Path(tempfile.mkdtemp(prefix="laap-contract-sidecar-"))
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )

    def ask(req):
        proc.stdin.write(json.dumps(req, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    try:
        assert ask({"id": 1, "op": "ping"})["ok"] is True
        contract = ask({"id": 2, "op": "contract"})["data"]
        assert contract["ok"] and contract["schema"] == SCHEMA, contract
        assert not validate_contract(contract["contract"]), contract
        assert contract["verify"]["ok"] is True, contract["verify"]
        remembered = ask({"id": 3, "op": "remember", "params": {
            "text": "用户喜欢猫", "kind": "fact", "subject": "用户", "predicate": "喜欢",
            "object": "猫", "source": "user_said"}})
        assert remembered["ok"] is True, remembered
        prov = ask({"id": 4, "op": "provenance"})["data"]
        assert prov["provenance"]["counts"]["user_said"] >= 1, prov
        state_out = ask({"id": 5, "op": "state"})["data"]
        assert state_out["contract"]["schema"] == SCHEMA, state_out.get("contract")
        ask({"id": 6, "op": "shutdown"})
        proc.stdin.close()
        assert proc.wait(timeout=20) == 0, proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()
        shutil.rmtree(state, ignore_errors=True)
    print("test_contract integration PASS")


def main():
    test_project_and_validate()
    print("test_project_and_validate PASS")
    test_transition_ledger_chain_and_tamper()
    print("test_transition_ledger_chain_and_tamper PASS")
    test_provenance_store()
    print("test_provenance_store PASS")
    test_port_export_import_roundtrip()
    print("test_port_export_import_roundtrip PASS")
    integration()
    print("test_contract PASS")


if __name__ == "__main__":
    main()
