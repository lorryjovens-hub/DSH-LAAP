#!/usr/bin/env python3
"""Passphrase-aware vault secret scrub: dry-run, backup, apply, idempotence."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "scrub_vault.py"
CLIENT = Path("/root/workspace/laap-client-core")
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(CLIENT))
PYTHON = Path(sys.executable)
SECRET = "ghp_" + "V" * 30
PASS = "vault-test-pass"


def _entries():
    from laap_memory.models import MemoryEntry, MemoryType
    return [
        MemoryEntry(entity_id="user", type=MemoryType.CONVERSATION,
                    content="用户说：这是权限 token " + SECRET, importance=0.8),
        MemoryEntry(entity_id="user", type=MemoryType.SEMANTIC,
                    content="事实：用户喜欢茶", importance=0.7),
    ]


def test_vault_scrub():
    from laap_memory.vault import MemoryVault

    root = Path(tempfile.mkdtemp(prefix="laap-vault-scrub-"))
    try:
        vault = MemoryVault(str(root / "memory.vault"), passphrase=PASS, enable_embeddings=False)
        for entry in _entries():
            vault.store(entry)
        vault.close()
        dry = subprocess.run(
            [str(PYTHON), str(SCRIPT), "--state-dir", str(root),
             "--passphrase", PASS],
            capture_output=True, text=True, timeout=120)
        assert dry.returncode == 0, dry.stdout + dry.stderr
        report = json.loads(dry.stdout)
        assert report["available"] and report["entries"] == 2, report
        assert report["changed_entries"] == 1, report
        assert SECRET not in dry.stdout
        # unchanged before apply
        vault = MemoryVault(str(root / "memory.vault"), passphrase=PASS, enable_embeddings=False)
        assert any(SECRET in e.content for e in vault.retrieve(limit=10))
        vault.close()

        applied = subprocess.run(
            [str(PYTHON), str(SCRIPT), "--state-dir", str(root),
             "--passphrase", PASS, "--apply"],
            capture_output=True, text=True, timeout=120)
        assert applied.returncode == 0, applied.stdout + applied.stderr
        report2 = json.loads(applied.stdout)
        assert report2["rewritten"] == 1 and report2["backup_dir"]
        backup = Path(report2["backup_dir"])
        assert (backup / "memory.vault").exists()
        vault = MemoryVault(str(root / "memory.vault"), passphrase=PASS, enable_embeddings=False)
        contents = [e.content for e in vault.retrieve(limit=10)]
        assert any("[REDACTED_GITHUB_TOKEN]" in text for text in contents), contents
        assert any("用户喜欢茶" in text for text in contents), contents
        assert not any(SECRET in text for text in contents)
        versions = [e.version for e in vault.retrieve(limit=10)]
        vault.close()
        assert versions
        again = subprocess.run(
            [str(PYTHON), str(SCRIPT), "--state-dir", str(root),
             "--passphrase", PASS],
            capture_output=True, text=True, timeout=120)
        assert json.loads(again.stdout)["changed_entries"] == 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    test_vault_scrub()
    print("test_vault_scrub PASS")


if __name__ == "__main__":
    main()
