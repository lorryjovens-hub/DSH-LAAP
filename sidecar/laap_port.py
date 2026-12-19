#!/usr/bin/env python3
"""User-owned LAAP state export / import (offline, no network).

    python sidecar/laap_port.py export --state-dir ~/.laap --out ~/laap-backup.tar.gz
    python sidecar/laap_port.py import --bundle ~/laap-backup.tar.gz --state-dir ~/.laap-restored

The bundle is a tar.gz with ``manifest.json`` (hashes/sizes), the canonical
``contract.json`` projection and ``state/`` containing the state directory.
Import is validated (schema, sizes, SHA-256, path safety) and refuses to write
into a non-empty directory unless ``--force`` is passed. Stop the sidecar (or
accept a possibly moving snapshot) for a fully consistent copy; the tool never
contacts the network and never uploads anything.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from laap_contract import canonical_json, digest, project, validate_contract, verify_state_dir  # noqa: E402

PORT_SCHEMA = "laap.port.v1"
MANIFEST = "manifest.json"
CONTRACT = "contract.json"
STATE_PREFIX = "state/"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha256_stream(fh: Any) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: fh.read(1 << 20), b""):
        h.update(chunk)
    return h.hexdigest()


def _collect_files(base: Path, out_path: Path) -> List[Path]:
    out_resolved = out_path.resolve()
    files: List[Path] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        if path.resolve() == out_resolved:
            continue
        parts = path.relative_to(base).parts
        if "__pycache__" in parts:
            continue
        name = path.name
        if name.endswith(".tmp") or name.endswith(".lock") or name.endswith("-shm"):
            continue
        files.append(path)
    return files


def _contract_for(base: Path) -> Optional[Dict[str, Any]]:
    latest = base / "state" / "contract.json"
    if latest.exists():
        try:
            obj = json.loads(latest.read_text(encoding="utf-8"))
            if not validate_contract(obj):
                return obj
        except Exception:  # noqa: BLE001
            pass
    lifeform = base / "lifeform.json"
    if lifeform.exists():
        try:
            obj = project(json.loads(lifeform.read_text(encoding="utf-8")))
            if not validate_contract(obj):
                return obj
        except Exception:  # noqa: BLE001
            pass
    return None


def export_bundle(state_dir: str | Path, out_path: str | Path) -> Dict[str, Any]:
    """Write a validated, self-describing backup bundle of the state directory."""
    base = Path(state_dir).expanduser().resolve()
    if not base.is_dir():
        raise FileNotFoundError(f"state directory not found: {base}")
    out = Path(out_path).expanduser().resolve()
    if out == base or base in out.parents:
        raise ValueError("output bundle must not be inside the state directory")
    files = _collect_files(base, out)
    entries = []
    for path in files:
        entries.append({
            "path": path.relative_to(base).as_posix(),
            "sha256": _sha256_file(path),
            "bytes": path.stat().st_size,
        })
    contract = _contract_for(base)
    manifest: Dict[str, Any] = {
        "schema": PORT_SCHEMA,
        "exported_at": round(time.time(), 3),
        "source_name": base.name,
        "files": entries,
    }
    if contract is not None:
        manifest["contract"] = {"schema": contract.get("schema"), "digest": digest(contract)}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    try:
        with tarfile.open(tmp, "w:gz") as tar:
            def add_bytes(name: str, data: bytes) -> None:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mtime = int(time.time())
                info.mode = 0o600
                tar.addfile(info, io.BytesIO(data))

            add_bytes(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
            if contract is not None:
                add_bytes(CONTRACT, canonical_json(contract).encode("utf-8"))
            for path in files:
                tar.add(path, arcname=STATE_PREFIX + path.relative_to(base).as_posix(),
                        recursive=False)
        os.replace(tmp, out)
    finally:
        if tmp.exists():
            tmp.unlink()
    return {"ok": True, "bundle": str(out), "files": len(entries),
            "bytes": sum(item["bytes"] for item in entries),
            "contract_digest": (manifest.get("contract") or {}).get("digest")}


def _safe_relpath(name: str) -> str:
    path = Path(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"unsafe archive path: {name}")
    return path.as_posix()


def import_bundle(bundle_path: str | Path, state_dir: str | Path,
                  force: bool = False) -> Dict[str, Any]:
    """Validate and extract a bundle into a fresh (or forced) state directory."""
    bundle = Path(bundle_path).expanduser().resolve()
    if not bundle.is_file():
        raise FileNotFoundError(f"bundle not found: {bundle}")
    target = Path(state_dir).expanduser().resolve()
    if target.exists() and any(target.iterdir()) and not force:
        raise FileExistsError(
            f"target state directory is not empty: {target}; use --force or a fresh directory"
        )
    with tarfile.open(bundle, "r:gz") as tar:
        members = tar.getmembers()
        by_name: Dict[str, tarfile.TarInfo] = {}
        for member in members:
            name = member.name
            if not member.isfile():
                raise ValueError(f"unsupported archive entry (not a regular file): {name}")
            if name in (MANIFEST, CONTRACT):
                pass
            elif name.startswith(STATE_PREFIX):
                _safe_relpath(name[len(STATE_PREFIX):])
            else:
                raise ValueError(f"unexpected archive entry: {name}")
            if name in by_name:
                raise ValueError(f"duplicate archive entry: {name}")
            by_name[name] = member
        if MANIFEST not in by_name:
            raise ValueError("bundle has no manifest.json")
        manifest = json.loads(tar.extractfile(MANIFEST).read().decode("utf-8"))
        if not isinstance(manifest, dict) or manifest.get("schema") != PORT_SCHEMA:
            raise ValueError("unsupported bundle schema")
        declared = manifest.get("files")
        if not isinstance(declared, list):
            raise ValueError("manifest.files missing")
        allowed: Dict[str, Dict[str, Any]] = {}
        for item in declared:
            if not isinstance(item, dict):
                raise ValueError("invalid manifest entry")
            rel = _safe_relpath(str(item.get("path") or ""))
            if not rel:
                raise ValueError("empty manifest path")
            allowed[STATE_PREFIX + rel] = item
        for name in by_name:
            if name.startswith(STATE_PREFIX) and name not in allowed:
                raise ValueError(f"undeclared archive entry: {name}")
        for name, item in allowed.items():
            member = by_name.get(name)
            if member is None:
                raise ValueError(f"missing archive entry: {name}")
            if member.size != int(item.get("bytes")):
                raise ValueError(f"size mismatch: {name}")
            stream = tar.extractfile(name)
            if stream is None:
                raise ValueError(f"cannot read archive entry: {name}")
            if _sha256_stream(stream) != item.get("sha256"):
                raise ValueError(f"checksum mismatch: {name}")
        contract_digest = (manifest.get("contract") or {}).get("digest")
        if CONTRACT in by_name:
            contract_obj = json.loads(tar.extractfile(CONTRACT).read().decode("utf-8"))
            if validate_contract(contract_obj):
                raise ValueError("invalid contract in bundle")
            if contract_digest and digest(contract_obj) != contract_digest:
                raise ValueError("contract digest mismatch")
        target.mkdir(parents=True, exist_ok=True)
        for name, item in allowed.items():
            destination = (target / item["path"]).resolve()
            if target not in destination.parents:
                raise ValueError(f"path escapes target: {item['path']}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            tmp = destination.with_name(destination.name + ".tmp")
            stream = tar.extractfile(name)
            if stream is None:
                raise ValueError(f"cannot read archive entry: {name}")
            with tmp.open("wb") as fh:
                shutil.copyfileobj(stream, fh)
            os.replace(tmp, destination)
    verification = verify_state_dir(target)
    return {"ok": True, "state_dir": str(target), "files": len(allowed),
            "contract_digest": contract_digest, "verify": verification}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export", help="export the state directory to a bundle")
    exp.add_argument("--state-dir", default=str(Path.home() / ".laap"))
    exp.add_argument("--out", required=True)
    imp = sub.add_parser("import", help="import a bundle into a fresh state directory")
    imp.add_argument("--bundle", required=True)
    imp.add_argument("--state-dir", required=True)
    imp.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "export":
        result = export_bundle(args.state_dir, args.out)
    else:
        result = import_bundle(args.bundle, args.state_dir, force=args.force)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
