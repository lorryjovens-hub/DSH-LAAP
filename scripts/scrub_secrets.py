#!/usr/bin/env python3
"""Offline secret scrub for LAAP state plaintext files.

Dry-run by default; --apply backs up changed files under backups/secret-scrub-*
before rewriting. Skips encrypted vault/SQLite binaries (rotating the leaked
credential and a passphrase-aware vault scrub remain separate hardening steps).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SIDECAR = SCRIPT_DIR.parent / "sidecar"
if str(SIDECAR) not in sys.path:
    sys.path.insert(0, str(SIDECAR))

from laap_redact import redact_sensitive  # noqa: E402

SKIP_DIRS = {"backups", "__pycache__", ".git"}
BINARY_SUFFIXES = (".db", ".vault", ".sqlite", ".sqlite3", "-wal", "-shm", ".png", ".jpg",
                   ".jpeg", ".gif", ".zip", ".gz", ".tar", ".pyc")
MAX_BYTES = 20 * 1024 * 1024


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _iter_files(base: Path) -> Tuple[List[Path], List[str]]:
    files: List[Path] = []
    skipped: List[str] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(base)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        name = path.name.lower()
        if name.endswith(BINARY_SUFFIXES) or "vault" in name:
            skipped.append(str(rel) + " (binary/encrypted)")
            continue
        try:
            if path.stat().st_size > MAX_BYTES:
                skipped.append(str(rel) + " (too large)")
                continue
        except OSError:
            continue
        files.append(path)
    return files, skipped


def scrub_state_dir(state_dir: str | Path, *, apply: bool = False) -> Dict[str, Any]:
    base = Path(state_dir).expanduser().resolve()
    report: Dict[str, Any] = {
        "state_dir": str(base), "apply": bool(apply), "files_scanned": 0,
        "files_changed": 0, "replacements": 0, "changed_files": [],
        "skipped": [], "backup_dir": "",
    }
    files, skipped = _iter_files(base)
    report["skipped"] = skipped
    changes: List[Tuple[Path, str, str]] = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001
            report["skipped"].append(str(path.relative_to(base)) + " (not utf8)")
            continue
        report["files_scanned"] += 1
        changed = redact_sensitive(text)
        if changed != text:
            replacements = max(1, changed.count("[REDACTED") - text.count("[REDACTED"))
            changes.append((path, text, changed))
            report["files_changed"] += 1
            report["replacements"] += replacements
            report["changed_files"].append(str(path.relative_to(base)))
    if apply and changes:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = base / "backups" / f"secret-scrub-{stamp}"
        backup.mkdir(parents=True, exist_ok=True)
        for path, _old, new in changes:
            rel = path.relative_to(base)
            target = backup / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            _atomic_write_text(path, new)
        report["backup_dir"] = str(backup)
    return report


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", default=str(Path.home() / ".laap"))
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--report", default="")
    args = parser.parse_args(argv)
    result = scrub_state_dir(args.state_dir, apply=args.apply)
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(encoded, encoding="utf-8")
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
