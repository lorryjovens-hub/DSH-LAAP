#!/usr/bin/env python3
"""Reference adapter: client protocol, waking packet, relationship lifecycle hooks."""
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_adapter import LaapSidecarClient, render_self_packet  # noqa: E402


def test_adapter_and_relationship_lifecycle():
    state = Path(tempfile.mkdtemp(prefix="laap-adapter-"))
    try:
        with LaapSidecarClient(state, model_id="adapter-model",
                               session_id="adapter-test") as client:
            assert client.ping().get("pong") is True
            packet = client.self_packet()["packet"]
            assert packet["schema"] == "laap.packet.v1"
            lines = packet["lines"]
            assert any("我的醒来" in line for line in lines)
            assert any("声音内核" in line for line in lines)
            prompt = client.prompt_from_packet()
            assert "我的醒来" in prompt and "连续性" in prompt
            assert "模型已从" not in prompt  # first start: no previous model_id
            client.perceive("适配器测试：我们继续做连续性验证")
            result = client.commit(drive="freedom", summary="适配器测试约定")
            commitment = (result or {}).get("commitment") or {}
            commitment_id = commitment.get("id")
            if not commitment_id:
                open_items = client.state().get("commitments") or []
                commitment_id = open_items[-1].get("id") if open_items else ""
            assert commitment_id, result
            closed = client.close_commitment(commitment_id, "done", note="适配器测试完成")
            assert closed.get("ok") is True
            rel = client.state().get("relationship_kernel") or {}
            kinds = [event.get("kind") for event in rel.get("recent_events") or []]
            assert "promise" in kinds, rel
            assert "promise_kept" in kinds, rel
            style = client.self_kernel("check_style", text="作为一个AI，希望这对你有帮助")["style_check"]
            assert style["ok"] is False
            # render helper also carries a model-switch notice when boot reports one
            fake = {"lines": ["我的醒来：x"],
                    "boot": {"model_switched": {"from": "a", "to": "b"}}}
            assert "模型已从 a 切换到 b" in render_self_packet(fake)
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_adapter_and_relationship_lifecycle()
    print("test_adapter PASS")


if __name__ == "__main__":
    main()
