#!/usr/bin/env python3
"""Body Schema v2: multi-body graph, senses, efference copy/agency, nociception."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_body_v2 import BodySchemaV2  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


class FakeBodySchema:
    def capability_ids(self):
        return ["file.read", "file.write", "shell.exec", "conversation.reply"]

    def wiring(self):
        return [
            {"signal": "user.message", "producer": "DSH", "consumer": "perceive",
             "latency": "即时", "arc": "reflex", "capability": "conversation.reply"},
            {"signal": "tool.error", "producer": "actuators", "consumer": "recovery",
             "latency": "秒级", "arc": "reflex", "capability": "shell.exec"},
        ]


def test_body_graph_and_signals():
    root = Path(tempfile.mkdtemp(prefix="laap-body2-"))
    try:
        body = BodySchemaV2(root / "schema_v2.json", body_schema=FakeBodySchema())
        summary = body.summary()
        assert summary["schema"] == "laap.body.v2"
        assert summary["bodies"] == 1 and summary["root_body"] == "dsh"
        assert summary["capabilities"] == 4
        # two legacy nerves + four intrinsic v2 nerves
        assert summary["nerves"] >= 6, summary
        assert any(b["id"] == "dsh" for b in summary["body_list"])
        # register a second body: phone sensors/effectors, own permissions
        result = body.register_body("phone", "android", capabilities=["notify", "screen"],
                                    sensors=["touch", "camera"], effectors=["tap"],
                                    permissions={"scope": "user-approved"}, risk="confirm")
        assert result["ok"]
        summary = body.summary()
        assert summary["bodies"] == 2
        ids = sorted(item["id"] for item in summary["body_list"])
        assert ids == ["dsh", "phone"], ids
        assert summary["capabilities"] == 6
        intero = body.record_signal("interoception", 0.6, source="energy", note="能量偏低")
        assert intero["kind"] == "interoception" and intero["intensity"] == 0.6
        pain = body.record_signal("nociception", 0.7, source="tool.error", note="失败")
        summary = body.summary()
        assert summary["signals"]["interoception"] == 1
        assert summary["signals"]["nociception"] == 1
        assert summary["nociception_total"] == 0.7
        assert summary["nerves_active"] >= 2, summary
        assert "身体图式 v2" in summary["line"]
        # persistence
        reloaded = BodySchemaV2(root / "schema_v2.json")
        rsummary = reloaded.summary()
        assert rsummary["bodies"] == 2
        assert rsummary["signals"]["nociception"] == 1
        assert rsummary["nociception_total"] == 0.7
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_efference_copy_agency_and_nociception():
    root = Path(tempfile.mkdtemp(prefix="laap-body2-agency-"))
    try:
        body = BodySchemaV2(root / "schema_v2.json", body_schema=FakeBodySchema())
        token = body.begin_action("file.write", expected_success=0.9, summary="写文件")
        good = body.finish_action(token["action_id"], success=True)
        assert good["matched"] is True
        assert abs(good["agency"] - 0.9) < 0.001, good
        assert good["nociception"] is None
        # failure against a confident prediction: large error + nociception
        token2 = body.begin_action("shell.exec", expected_success=0.9, summary="执行命令")
        bad = body.finish_action(token2["action_id"], success=False, error="permission denied")
        assert bad["matched"] is False and bad["agency"] == 0.1
        assert bad["nociception"] and bad["nociception"]["intensity"] >= 0.5
        agency = body.summary()["agency"]
        assert agency["actions"] == 2 and agency["matches"] == 1
        assert agency["rate"] == 0.5 and agency["mean_error"] == 0.5
        assert agency["last"]["agency"] == 0.1
        # unexpected success against low prediction: agency is lower, no nociception
        token3 = body.begin_action("file.read", expected_success=0.2)
        surprise = body.finish_action(token3["action_id"], success=True)
        assert surprise["matched"] is False and surprise["agency"] == 0.2
        assert surprise["nociception"] is None
        # unknown action id still records honestly with neutral expectation
        orphan = body.finish_action("missing-action", success=False, error="lost")
        assert orphan["expected_success"] == 0.5 and orphan["nociception"]
        reloaded = BodySchemaV2(root / "schema_v2.json")
        assert reloaded.summary()["agency"]["actions"] == 4
        assert len(reloaded.data["actions"]) == 4
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "body-test"],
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


def test_sidecar_body_v2_integration():
    state = Path(tempfile.mkdtemp(prefix="laap-body2-sidecar-"))
    try:
        out, code, err = _run_session(state, [
            {"id": 1, "op": "state"},
            {"id": 2, "op": "body_v2", "params": {"action": "register_body", "body_id": "phone",
                                                  "platform": "android",
                                                  "capabilities": ["notify"], "sensors": ["touch"],
                                                  "effectors": ["tap"]}},
            {"id": 3, "op": "body_v2", "params": {"action": "record_signal",
                                                  "kind": "interoception", "intensity": 0.4,
                                                  "source": "energy", "note": "低电量"}},
            {"id": 4, "op": "tool_verify", "params": {"tool": "file.write", "ok": True,
                                                      "args": {"path": "x"}, "output": "ok"}},
            {"id": 5, "op": "state"},
            {"id": 6, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in out:
            assert item.get("ok") is True, item
        first = out[0]["data"]
        assert first["body_v2"]["schema"] == "laap.body.v2"
        assert first["body_v2"]["bodies"] == 1
        assert first["body_v2"]["capabilities"] >= 1
        assert out[1]["data"]["body_v2"]["bodies"] == 2
        assert out[2]["data"]["body_v2"]["signals"]["interoception"] == 1
        final = out[4]["data"]
        assert final["body_v2"]["agency"]["actions"] >= 1
        assert final["body_v2"]["nerves_active"] >= 1
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_body_graph_and_signals()
    print("test_body_graph_and_signals PASS")
    test_efference_copy_agency_and_nociception()
    print("test_efference_copy_agency_and_nociception PASS")
    test_sidecar_body_v2_integration()
    print("test_sidecar_body_v2_integration PASS")
    print("test_body_v2 PASS")


if __name__ == "__main__":
    main()
