#!/usr/bin/env python3
"""Daily self-review diary: deterministic content, evidence, sidecar reflect/restart."""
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

from laap_diary import DiaryEngine  # noqa: E402

LAAP_ROOT = Path("/root/workspace/laap-AGI")
PYTHON = Path(sys.executable)


def test_diary_engine_render_and_evidence():
    root = Path(tempfile.mkdtemp(prefix="laap-diary-"))
    try:
        engine = DiaryEngine(root / "diary.json", root / "diary")
        facts = {
            "user_quotes": ["继续做，把日记也补上"], "frames": 7, "user_msgs": 2,
            "reflections": 1, "action_results": 2, "action_success": 1,
            "promises_kept": 1, "promises_dropped": 1,
            "open_commitments": ["核对冲突"], "agency_line": "我正在自己推进：写日记",
            "relationship_line": "相识 19 天", "growth_line": "聊过 137 次",
            "beliefs_line": "信念：2 条有效，0 条冲突", "narrative_line": "第 1 章",
        }
        entry = engine.write_entry("2026-12-20", facts,
                                   evidence={"frame_seqs": [1, 2, 3]})
        text = entry["text"]
        assert "2026-12-20" in text and "继续做，把日记也补上" in text
        assert "兑现承诺 1 件" in text and "放下 1 件" in text
        assert "意识流共 7 帧" in text and "行动结果 2 条" in text
        assert "没有补写" in text
        assert entry["evidence"]["frame_seqs"] == [1, 2, 3]
        path = root / "diary" / "2026-12-20.md"
        assert path.exists() and path.read_text(encoding="utf-8") == text
        same = engine.write_entry("2026-12-20", facts, evidence={"frame_seqs": [1, 2, 3]})
        assert same["text"] == text
        assert len(engine.entries) == 1
        assert engine.summary()["latest_date"] == "2026-12-20"
        assert engine.get("2026-12-20")["text"] == text
        # persisted reload
        again = DiaryEngine(root / "diary.json", root / "diary")
        assert again.summary()["entries"] == 1
        assert "继续做" in again.get("")["text"]
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _run_session(state_dir, requests):
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0"})
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "laap_sidecar.py"), "--root", str(LAAP_ROOT),
         "--state-dir", str(state_dir), "--model-id", "diary-test"],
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


def test_sidecar_reflect_writes_diary_and_restart():
    state = Path(tempfile.mkdtemp(prefix="laap-diary-sidecar-"))
    try:
        first, code, err = _run_session(state, [
            {"id": 1, "op": "perceive", "params": {"text": "继续做，把日记也补上", "role": "user"}},
            {"id": 2, "op": "reflect", "params": {"output": "实现日记并验证", "success": True,
                                                  "connection": True}},
            {"id": 3, "op": "diary", "params": {"action": "get"}},
            {"id": 4, "op": "self_packet"},
            {"id": 5, "op": "shutdown"},
        ])
        assert code == 0, err
        for item in first:
            assert item.get("ok") is True, item
        entry = first[2]["data"]["result"]
        assert entry and entry["text"]
        assert "继续做，把日记也补上" in entry["text"], entry
        assert entry["evidence"].get("date") == time.strftime("%Y-%m-%d")
        path = state / "diary" / f"{entry['date']}.md"
        assert path.exists(), path
        st = first[3]["data"]["packet"]["state"]["diary"]
        assert st["entries"] >= 1 and st["latest_date"] == entry["date"]
        assert any("我今天的日记" in line for line in first[3]["data"]["lines"]), first[3]["data"]["lines"]
        # restart persists the diary
        second, code2, err2 = _run_session(state, [
            {"id": 1, "op": "diary", "params": {"action": "summary"}},
            {"id": 2, "op": "diary", "params": {"action": "list"}},
            {"id": 3, "op": "shutdown"},
        ])
        assert code2 == 0, err2
        for item in second:
            assert item.get("ok") is True, item
        assert second[0]["data"]["diary"]["entries"] >= 1
        assert any(x["date"] == entry["date"] for x in second[1]["data"]["result"])
    finally:
        shutil.rmtree(state, ignore_errors=True)


def main():
    test_diary_engine_render_and_evidence()
    print("test_diary_engine_render_and_evidence PASS")
    test_sidecar_reflect_writes_diary_and_restart()
    print("test_sidecar_reflect_writes_diary_and_restart PASS")
    print("test_diary PASS")


if __name__ == "__main__":
    main()
