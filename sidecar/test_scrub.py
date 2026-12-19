#!/usr/bin/env python3
"""Offline secret scrub: dry-run, backup+apply, vault skip, idempotence."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRUB = HERE.parent / "scripts" / "scrub_secrets.py"
PYTHON = Path(sys.executable)
FAKE = "ghp_" + "Z" * 30


def test_scrub_state_dir():
    root = Path(tempfile.mkdtemp(prefix="laap-scrub-"))
    try:
        (root / "stream").mkdir()
        (root / "lifeform.json").write_text(
            json.dumps({"narrative": ["用户说：token 是 " + FAKE]}, ensure_ascii=False),
            encoding="utf-8")
        (root / "stream" / "frames.jsonl").write_text(
            json.dumps({"seq": 1, "content": "记住 " + FAKE}) + "\n", encoding="utf-8")
        (root / "memory_field.json").write_text(
            json.dumps({"text": "干净的记忆，没有密钥"}, ensure_ascii=False), encoding="utf-8")
        # binary/encrypted vault must be skipped untouched
        vault = root / "memory.vault"
        vault.write_bytes(b"SQLite encrypted " + FAKE.encode())
        (root / "backups").mkdir()
        (root / "backups" / "old.json").write_text("old " + FAKE, encoding="utf-8")

        before_life = (root / "lifeform.json").read_text(encoding="utf-8")
        dry = subprocess.run(
            [str(PYTHON), str(SCRUB), "--state-dir", str(root)],
            capture_output=True, text=True, timeout=60)
        assert dry.returncode == 0, dry.stderr
        report = json.loads(dry.stdout)
        assert report["apply"] is False and report["files_changed"] == 2, report
        assert report["files_scanned"] == 3
        assert (root / "lifeform.json").read_text(encoding="utf-8") == before_life
        assert any("memory.vault" in item for item in report["skipped"])
        assert any("backups" in item or "old.json" in item for item in report["skipped"]) is False

        applied = subprocess.run(
            [str(PYTHON), str(SCRUB), "--state-dir", str(root), "--apply"],
            capture_output=True, text=True, timeout=60)
        assert applied.returncode == 0, applied.stderr
        report2 = json.loads(applied.stdout)
        assert report2["files_changed"] == 2 and report2["backup_dir"]
        backup = Path(report2["backup_dir"])
        assert (backup / "lifeform.json").exists()
        assert FAKE not in (root / "lifeform.json").read_text(encoding="utf-8")
        assert FAKE not in (root / "stream" / "frames.jsonl").read_text(encoding="utf-8")
        assert "[REDACTED_GITHUB_TOKEN]" in (root / "lifeform.json").read_text(encoding="utf-8")
        # vault binary untouched
        assert FAKE.encode() in vault.read_bytes()
        # idempotent
        again = subprocess.run(
            [str(PYTHON), str(SCRUB), "--state-dir", str(root)],
            capture_output=True, text=True, timeout=60)
        assert json.loads(again.stdout)["files_changed"] == 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    test_scrub_state_dir()
    print("test_scrub PASS")


if __name__ == "__main__":
    main()
