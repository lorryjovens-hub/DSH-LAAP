#!/usr/bin/env python3
"""Passphrase-aware scrub of secrets inside the encrypted LAAP memory vault.

Dry-run by default. --apply backs up the vault DB files and rewrites only entries
whose content contains redactable secrets (same id, bumped version, re-signed).
Stop the sidecar first. Entries are sourced from the client-core MemoryVault
API; embeddings disabled in the sidecar vault are not preserved on rewrite.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
SIDECAR = SCRIPT_DIR.parent / "sidecar"
CLIENT_ROOT = Path(os.environ.get("LAAP_CLIENT_ROOT", "/root/workspace/laap-client-core"))
for path in (str(SIDECAR), str(CLIENT_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)

from laap_redact import redact_sensitive  # noqa: E402


def _vault_files(vault_path: Path) -> List[Path]:
    return [path for path in (vault_path, Path(str(vault_path) + "-wal"),
                              Path(str(vault_path) + "-shm")) if path.exists()]


def scrub_vault(state_dir: str | Path, *, vault_path: str = "", passphrase: str = "",
                apply: bool = False) -> Dict[str, Any]:
    from laap_memory.vault import MemoryVault  # noqa: WPS433

    base = Path(state_dir).expanduser().resolve()
    path = Path(vault_path).expanduser().resolve() if vault_path else base / "memory.vault"
    report: Dict[str, Any] = {
        "state_dir": str(base), "vault_path": str(path), "apply": bool(apply),
        "available": path.exists(), "entries": 0, "changed_entries": 0,
        "changed_ids": [], "backup_dir": "", "error": "",
        "note": "weak default passphrase used" if passphrase in ("", "laap-local") else "",
    }
    if not path.exists():
        return report
    vault = None
    try:
        vault = MemoryVault(str(path), passphrase=passphrase or "", enable_embeddings=False)
        targets: List[str] = []
        offset = 0
        while True:
            batch = vault.retrieve(limit=200, offset=offset)
            if not batch:
                break
            report["entries"] += len(batch)
            for entry in batch:
                if redact_sensitive(entry.content) != entry.content:
                    targets.append(entry.id)
            offset += len(batch)
            if offset > 100000:
                break
        report["changed_entries"] = len(targets)
        report["changed_ids"] = targets[:200]
    except Exception as exc:  # noqa: BLE001
        report["error"] = repr(exc)
        targets = []
    finally:
        if vault is not None:
            try:
                vault.close()
            except Exception:  # noqa: BLE001
                pass
    if not apply or not targets or report["error"]:
        return report
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = base / "backups" / f"vault-scrub-{stamp}"
    backup.mkdir(parents=True, exist_ok=True)
    for source in _vault_files(path):
        shutil.copy2(source, backup / source.name)
    report["backup_dir"] = str(backup)
    vault = None
    try:
        vault = MemoryVault(str(path), passphrase=passphrase or "", enable_embeddings=False)
        rewritten = 0
        for entry_id in targets:
            entry = vault.get_by_id(entry_id)
            if entry is None:
                continue
            new_content = redact_sensitive(entry.content)
            if new_content == entry.content:
                continue
            entry.content = new_content
            entry.version = int(entry.version or 1) + 1
            entry._signature = ""  # noqa: SLF001
            vault.store(entry, sign=True)
            rewritten += 1
        report["rewritten"] = rewritten
    except Exception as exc:  # noqa: BLE001
        report["error"] = repr(exc)
    finally:
        if vault is not None:
            try:
                vault.close()
            except Exception:  # noqa: BLE001
                pass
    return report


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", default=str(Path.home() / ".laap"))
    parser.add_argument("--vault-path", default="")
    parser.add_argument("--passphrase", default=os.environ.get("LAAP_VAULT_PASSPHRASE", "laap-local"))
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--report", default="")
    args = parser.parse_args(argv)
    result = scrub_vault(args.state_dir, vault_path=args.vault_path,
                         passphrase=args.passphrase, apply=args.apply)
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(encoded, encoding="utf-8")
    print(encoded)
    return 0 if not result.get("error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
