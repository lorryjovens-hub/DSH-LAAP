#!/usr/bin/env python3
"""Identity kernel, voice store/style check, relationship kernel and model-switch boot."""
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

from laap_identity_kernel import IdentityKernel  # noqa: E402
from laap_voice import VoiceStore, check_style  # noqa: E402
from laap_relationship import RelationshipKernel, days_since  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def test_identity_kernel_contract_and_mismatch():
    root = Path(tempfile.mkdtemp(prefix="laap-id-"))
    try:
        path = root / "identity_kernel.json"
        persona = {"name": "LAAP", "archetype": "deepseek", "origin": "laap-AGI",
                   "born_at": "2026-11", "anchor": "Lorry Jovens / LAAP"}
        identity = {"anchor": "Lorry Jovens / LAAP", "anchor_fingerprint": "lf-test"}
        kernel = IdentityKernel(path, persona=persona, identity=identity)
        summary = kernel.summary()
        assert summary["name"] == "LAAP" and summary["anchor"] == "Lorry Jovens / LAAP"
        assert summary["digest"] and summary["values_line"]
        assert "先给判断，再展开" in summary["voice_line"]
        assert not kernel.tampered and not kernel.mismatch
        # reload is stable
        reloaded = IdentityKernel(path, persona=persona, identity=identity)
        assert reloaded.contract["digest"] == kernel.contract["digest"]
        assert not reloaded.mismatch
        # a client passing another name does not overwrite the kernel; it flags mismatch
        other = IdentityKernel(path, persona={"name": "小助手", "anchor": "X"},
                               identity={"anchor": "X"})
        assert other.mismatch and any("name" in item for item in other.mismatch)
        assert other.summary()["name"] == "LAAP"
        # explicit voice update changes version/digest and is allowed
        before_version = int(kernel.contract["version"])
        before_digest = kernel.contract.get("digest")
        updated = kernel.update_voice({"address_user": "阿澈", "pace": "照常"})
        assert int(updated["version"]) == before_version + 1
        assert updated["digest"] != before_digest
        assert "阿澈" in kernel.voice_line()
        fresh = IdentityKernel(path, persona=persona, identity=identity)
        assert not fresh.tampered and "阿澈" in fresh.voice_line()
        # manual edit is detected as tampering
        tampered = json.loads(path.read_text(encoding="utf-8"))
        tampered["name"] = "被改掉的名字"
        path.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
        bad = IdentityKernel(path, persona=persona, identity=identity)
        assert bad.tampered is True and "digest mismatch" in bad.error
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_voice_store_and_style_check():
    root = Path(tempfile.mkdtemp(prefix="laap-voice-"))
    try:
        store = VoiceStore(root / "voice" / "exemplars.jsonl")
        assert store.add("先给判断，再展开。", context="技术讨论") is not None
        assert store.add("先给判断，再展开。") is None  # dedupe
        assert store.add("短") is None  # too short
        assert store.add("我更喜欢短句、有节奏地说。", context="风格") is not None
        assert len(store.recent(5)) == 2
        reloaded = VoiceStore(root / "voice" / "exemplars.jsonl")
        assert len(reloaded.recent(5)) == 2
        flagged = check_style("作为一个AI，我理解你的感受。")
        assert flagged["ok"] is False and len(flagged["issues"]) >= 2, flagged
        good = check_style("我先说结论：这件事能修。两处要改，我直接动手。")
        assert good["ok"] is True, good
        banned = check_style("这是口号式夸张。", {"avoid": ["口号式夸张"]})
        assert banned["ok"] is False and "风格禁止项" in banned["issues"][0]
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_relationship_kernel_timeline():
    root = Path(tempfile.mkdtemp(prefix="laap-rel-"))
    try:
        path = root / "relationship.json"
        since = time.time() - 10 * 86400
        kernel = RelationshipKernel(path)
        bond = {"attachment_stage": "初识", "bond_level": 8.4, "total_interactions": 7,
                "milestones": ["✨ 初次觉醒 — 我们的故事从此开始"]}
        summary = kernel.ensure(since=since, user_name="阿澈", bond=bond)
        assert summary["days"] >= 10 and summary["events_count"] == 1
        assert summary["user_name"] == "阿澈" and summary["stage"] == "初识"
        assert kernel.add_event("preference", "用户喜欢短句、直接的表达") is True
        assert kernel.add_event("preference", "用户喜欢短句、直接的表达") is False  # dedupe
        assert kernel.add_event("boundary", "不要擅自安装软件") is True
        # syncing the same bond again must not duplicate milestones
        again = kernel.ensure(since=since, user_name="阿澈", bond=bond)
        assert again["events_count"] == 3, again
        assert again["line"].startswith("相识 ") and "关系时间线 3 条" in again["line"]
        reloaded = RelationshipKernel(path)
        assert reloaded.summary()["events_count"] == 3
        assert any(event["kind"] == "preference"
                   for event in reloaded.recent_events(5))
        assert days_since(0) == 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_session(state_dir, requests, model_id="model-a"):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", model_id, "--session-id", "s-test"],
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


def test_sidecar_model_switch_keeps_kernel():
    state = Path(tempfile.mkdtemp(prefix="laap-kernel-sidecar-"))
    try:
        first, code, err = _run_session(state, [
            {"id": 1, "op": "state"},
            {"id": 2, "op": "self_kernel", "params": {"action": "summary"}},
            {"id": 3, "op": "self_packet"},
            {"id": 4, "op": "shutdown"},
        ], model_id="model-a")
        assert code == 0, err
        for item in first:
            assert item.get("ok") is True, item
        st1 = first[0]["data"]
        kernel1 = st1["identity_kernel"]
        assert kernel1["name"] == "LAAP" and kernel1["digest"]
        assert st1["relationship_kernel"]["line"]
        assert st1["voice"]["available"] is True
        assert st1["boot"]["model_id"] == "model-a"
        packet = first[2]["data"]["packet"]
        assert packet["schema"] == "laap.packet.v1", packet
        assert packet["identity"]["name"] == "LAAP"
        assert packet["relationship"]["line"]
        assert packet["lines"] and any("声音内核" in line for line in packet["lines"])
        assert first[2]["data"]["lines"] == packet["lines"]

        second, code2, err2 = _run_session(state, [
            {"id": 1, "op": "state"},
            {"id": 2, "op": "self_kernel", "params": {"action": "check_style",
                                                       "text": "作为一个AI，我理解你的感受"}},
            {"id": 3, "op": "self_kernel", "params": {"action": "voice_exemplar",
                                                       "text": "先给结论：能修，两处要改。"}},
            {"id": 4, "op": "self_kernel", "params": {"action": "relationship_event",
                                                       "kind": "preference",
                                                       "text": "用户喜欢短句"}},
            {"id": 5, "op": "shutdown"},
        ], model_id="model-b")
        assert code2 == 0, err2
        st2 = second[0]["data"]
        assert st2["boot"]["model_switched"] == {"from": "model-a", "to": "model-b"}, st2["boot"]
        assert "模型切换" in st2["boot"]["line"]
        assert st2["identity_kernel"]["digest"] == kernel1["digest"]
        assert st2["identity_kernel"]["name"] == "LAAP"
        assert second[1]["data"]["style_check"]["ok"] is False
        assert second[2]["data"]["voice"]["store"]["exemplars"] == 1
        assert second[3]["data"]["relationship_kernel"]["events_count"] >= 1
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_identity_kernel_contract_and_mismatch()
    print("test_identity_kernel_contract_and_mismatch PASS")
    test_voice_store_and_style_check()
    print("test_voice_store_and_style_check PASS")
    test_relationship_kernel_timeline()
    print("test_relationship_kernel_timeline PASS")
    test_sidecar_model_switch_keeps_kernel()
    print("test_sidecar_model_switch_keeps_kernel PASS")
    print("test_self_kernel PASS")


if __name__ == "__main__":
    main()
