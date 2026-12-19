#!/usr/bin/env python3
"""Persona layer: character sheet, verifiable life facts, self-story snapshots, owner facts, time context."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_persona import PersonaEngine  # noqa: E402
from laap_beliefs import extract_owner_facts  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def test_persona_engine_seed_edit_snapshot_rollback():
    root = Path(tempfile.mkdtemp(prefix="laap-persona-"))
    try:
        engine = PersonaEngine(root / "persona.json")
        summary = engine.ensure(
            persona={"name": "LAAP", "archetype": "deepseek", "origin": "laap-AGI",
                     "born_at": "2026-11"},
            identity_contract={"values": [{"name": "honesty"}, {"name": "growth"}],
                               "boundaries": ["不编造记忆"]},
            voice_line="先给判断，再展开", relationship_line="相识 19 天",
            life_facts=["出生于 2026-11", "我们相识 19 天"],
            self_story="第一段自述", now=1_800_000_000)
        assert summary["name"] == "LAAP"
        assert summary["character"]["values"] == ["honesty", "growth"]
        assert "不编造记忆" in summary["character"]["boundaries"]
        # tastes are not invented by code
        assert "likes" not in summary["character"]
        lines = summary["prompt_lines"]
        assert any("我是谁" in line for line in lines)
        assert any("生活事实" in line and "相识 19 天" in line for line in lines)
        assert any("最近的自述" in line for line in lines)
        # user-gated character update creates a snapshot and bumps version
        edited = engine.update_character({"likes": ["架构讨论", "写代码"],
                                          "speech_habits": ["先给判断"]}, now=1_800_000_100)
        assert edited["version"] == 2 and edited["character"]["likes"] == ["架构讨论", "写代码"]
        assert edited["snapshots"] >= 2
        # self story refresh snapshots history, repeated same text is a no-op
        assert engine.refresh_self_story("第二段自述", source="narrative",
                                         evidence={"chapter": "c1"}, now=1_800_000_200) is True
        assert engine.refresh_self_story("第二段自述", now=1_800_000_300) is False
        assert engine.summary()["self_story"] == "第二段自述"
        # rollback latest snapshot restores the state before the story change
        restored = engine.rollback()
        assert restored["ok"], restored
        after = engine.summary()
        assert after["self_story"] == "第一段自述", after
        assert "架构讨论" in (after["character"].get("likes") or []), after
        # markdown export includes persona and history
        md_path = engine.export_markdown()
        text = Path(md_path).read_text(encoding="utf-8")
        assert "LAAP" in text and "生活事实" in text
        assert "第二段自述" not in text
        persisted = PersonaEngine(root / "persona.json").summary()
        assert persisted["self_story"] == "第一段自述"
        assert (root / "persona.md").exists()
        # snapshots files exist and can be listed
        assert list((root / "persona_history").glob("persona-*.json"))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_owner_fact_extraction():
    facts = extract_owner_facts("我叫阿澈，我喜欢猫，我不喜欢香菜")
    pairs = {(f["predicate"], f["object"]) for f in facts}
    assert ("名字", "阿澈") in pairs, facts
    assert ("喜欢", "猫") in pairs, facts
    assert ("讨厌", "香菜") in pairs, facts
    assert extract_owner_facts("你喜欢什么？") == []
    assert extract_owner_facts("我觉得今天好累") == []
    assert extract_owner_facts("我住在杭州") == [
        {"predicate": "住在", "object": "杭州", "functional": True,
         "note": "auto-extracted from user message"}]


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "persona-test"],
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


def test_sidecar_persona_time_ownerfacts_and_restart():
    state = Path(tempfile.mkdtemp(prefix="laap-persona-sidecar-"))
    try:
        first, code, err = _run_session(state, [
            {"id": 1, "op": "perceive", "params": {"text": "我叫阿澈，我喜欢猫", "role": "user"}},
            {"id": 2, "op": "state"},
            {"id": 3, "op": "persona", "params": {"action": "update",
                                                  "character": {"likes": ["架构讨论"]}}},
            {"id": 4, "op": "persona", "params": {"action": "export"}},
            {"id": 5, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in first:
            assert item.get("ok") is True, item
        st = first[1]["data"]
        persona = st["persona_engine"]
        assert persona["available"] and persona["name"] == "LAAP", persona
        assert any("我是谁" in line for line in persona["prompt_lines"])
        assert "名字：阿澈" in st["beliefs"]["owner_facts"], st["beliefs"]
        assert any("喜欢：猫" in f for f in st["beliefs"]["owner_facts"])
        assert st["temporal"]["last_user_at"] > 0
        assert "当前时间" in st["temporal"]["line"] and "别自己编" in st["temporal"]["line"]
        updated = first[2]["data"]["persona_engine"]
        assert "架构讨论" in (updated["character"].get("likes") or []), updated
        exported = first[3]["data"]["result"]["path"]
        assert Path(exported).exists() and Path(exported).name == "persona.md"
        # restart persists character/likes and beliefs; time context survives
        second, code2, err2 = _run_session(state, [
            {"id": 1, "op": "state"},
            {"id": 2, "op": "self_packet"},
            {"id": 3, "op": "shutdown"},
        ])
        assert code2 == 0, err2
        for item in second:
            assert item.get("ok") is True, item
        st2 = second[0]["data"]
        assert "架构讨论" in (st2["persona_engine"]["character"].get("likes") or [])
        assert any("名字：阿澈" in f for f in st2["beliefs"]["owner_facts"])
        packet = second[1]["data"]
        lines = packet.get("lines") or []
        assert any("【现在】" in line for line in lines), lines
        assert any("我是谁" in line for line in lines), lines
        assert packet["packet"]["state"]["persona"]["name"] == "LAAP"
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_persona_engine_seed_edit_snapshot_rollback()
    print("test_persona_engine_seed_edit_snapshot_rollback PASS")
    test_owner_fact_extraction()
    print("test_owner_fact_extraction PASS")
    test_sidecar_persona_time_ownerfacts_and_restart()
    print("test_sidecar_persona_time_ownerfacts_and_restart PASS")
    print("test_persona PASS")


if __name__ == "__main__":
    main()
