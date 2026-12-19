#!/usr/bin/env python3
"""Narrative chapters from event frames + metacognitive gating of decisions."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from laap_dynamics import metacognitive_gate  # noqa: E402
from laap_narrative import NarrativeEngine  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


class FakeStream:
    def __init__(self, frames):
        self.frames = frames

    def recent(self, limit=100, kinds=None):
        return list(self.frames)[-limit:]


def _frame(seq, kind, content, model_id="m1", **meta):
    return {"seq": seq, "kind": kind, "content": content,
            "model_id": model_id, "meta": meta, "ts": 1_800_000_000.0 + seq}


def test_narrative_engine_build_and_persistence():
    root = Path(tempfile.mkdtemp(prefix="laap-narr-"))
    try:
        frames = [
            _frame(1, "boot", "醒来：从状态恢复"),
            _frame(2, "perception.user", "用户说：继续优化记忆架构"),
            _frame(3, "perception.user", "用户说：把连续性做好"),
            _frame(4, "action.result", "工具 file.write：成功（independent）",
                   tool="file.write", success=True, independent=True),
            _frame(5, "action.result", "工具 shell.exec：失败", tool="shell.exec",
                   success=False, independent=False),
            _frame(6, "reflection", "完成本轮架构整理"),
            _frame(7, "dynamics.cycle", "注意：需求 — 被排除"),
            _frame(8, "summary", "旧总结 — 被排除"),
        ]
        engine = NarrativeEngine(root / "narrative.json")
        chapter = engine.build(
            FakeStream(frames), force=False,
            commitments=[{"summary": "跨模型一致性验证"}], pending="写周报",
            model_id="m1",
        )
        assert chapter is not None
        assert chapter["title"].startswith("第1章")
        assert chapter["first_seq"] == 1 and chapter["last_seq"] == 6
        assert chapter["frame_count"] == 6  # dynamics.cycle/summary excluded
        assert "2 次用户对话" in chapter["summary"]
        assert "2 次行动" in chapter["summary"] and "独立核验 1" in chapter["summary"]
        assert "未完成：跨模型一致性验证；写周报" in chapter["summary"]
        assert chapter["open_loops"] == ["跨模型一致性验证", "写周报"]
        assert chapter["evidence"]["frame_seqs"] == [1, 2, 3, 4, 5, 6]
        assert chapter["source"] == "deterministic"
        # no new frames -> no new chapter
        assert engine.build(FakeStream(frames), force=False) is None
        # explicit force with one new frame builds next chapter
        frames.append(_frame(9, "sleep", "进入睡眠"))
        second = engine.build(FakeStream(frames), force=True, model_id="m2")
        assert second and second["title"].startswith("第2章")
        assert engine.summary()["chapters"] == 2
        assert "第2章" in engine.current_line()
        reloaded = NarrativeEngine(root / "narrative.json")
        assert reloaded.summary()["chapters"] == 2
        assert reloaded.current()["id"] == second["id"]
        assert reloaded.summary()["current"]["source"] == "deterministic"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_metacognitive_gate():
    allow = {"decision": "allow", "because": "能力自评够", "action": "x"}
    gated = metacognitive_gate(allow, {"mode": "recover_or_verify", "uncertain": True,
                                       "confidence": 0.2})
    assert gated["decision"] == "verify_first"
    assert gated["metacognitive"]["downgraded"] is True
    assert len(gated["metacognitive"]["reasons"]) == 3
    assert "元认知门" in gated["because"]
    # a confident, normal cycle leaves allow unchanged
    unchanged = metacognitive_gate(allow, {"mode": "respond", "uncertain": False,
                                           "confidence": 0.8})
    assert unchanged["decision"] == "allow" and "metacognitive" not in unchanged
    # refuse/confirm are never softened by a gate
    refuse = metacognitive_gate({"decision": "refuse", "because": "红线"}, {"uncertain": True})
    assert refuse["decision"] == "refuse"
    assert refuse["metacognitive"]["downgraded"] is False
    confirm = metacognitive_gate({"decision": "confirm", "because": "需确认"},
                                 {"mode": "recover_or_verify", "confidence": 0.3})
    assert confirm["decision"] == "confirm"
    assert confirm["metacognitive"]["downgraded"] is False


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "m-narr"],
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


def test_sidecar_narrative_and_boot_chapter():
    state = Path(tempfile.mkdtemp(prefix="laap-narr-sidecar-"))
    try:
        first, code, err = _run_session(state, [
            {"id": 1, "op": "perceive", "params": {"text": "继续做认知架构", "role": "user"}},
            {"id": 2, "op": "commit", "params": {"drive": "freedom", "summary": "完成自传章节"}},
            {"id": 3, "op": "reflect", "params": {"output": "完成叙事与元认知门",
                                                  "success": True, "connection": True}},
            {"id": 4, "op": "narrative", "params": {"action": "build"}},
            {"id": 5, "op": "stream", "params": {"limit": 30}},
            {"id": 6, "op": "state"},
            {"id": 7, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in first:
            assert item.get("ok") is True, item
        built = first[3]["data"]
        assert built["chapter"] and built["chapter"]["summary"], built
        st = first[5]["data"]
        narrative = st["narrative_engine"]
        assert narrative["chapters"] >= 1 and narrative["line"]
        kinds = [frame["kind"] for frame in first[4]["data"]["frames"]]
        assert "summary" in kinds, kinds
        # restart: boot includes the previous chapter and narrative persists
        second, code2, err2 = _run_session(state, [
            {"id": 1, "op": "state"},
            {"id": 2, "op": "shutdown"},
        ])
        assert code2 == 0, err2
        boot = second[0]["data"]["boot"]
        assert boot.get("chapter"), boot
        assert "上一章" in boot["line"], boot["line"]
        assert second[0]["data"]["narrative_engine"]["chapters"] >= 1
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_narrative_engine_build_and_persistence()
    print("test_narrative_engine_build_and_persistence PASS")
    test_metacognitive_gate()
    print("test_metacognitive_gate PASS")
    test_sidecar_narrative_and_boot_chapter()
    print("test_sidecar_narrative_and_boot_chapter PASS")
    print("test_narrative PASS")


if __name__ == "__main__":
    main()
