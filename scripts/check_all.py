#!/usr/bin/env python3
"""Unified regression entry: all sidecar/test_*.py plus JS syntax check."""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Tuple

ROOT = Path(__file__).resolve().parent.parent


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=420.0, help="seconds per test file")
    parser.add_argument("--match", default="test_*.py", help="glob under sidecar/")
    args = parser.parse_args(argv)
    tests = sorted((ROOT / "sidecar").glob(args.match))
    results: List[Tuple[str, bool, float, str]] = []
    started = time.time()
    for test in tests:
        t0 = time.time()
        try:
            proc = subprocess.run([sys.executable, str(test)], cwd=str(ROOT),
                                  capture_output=True, text=True, timeout=args.timeout)
            ok = proc.returncode == 0
            tail = (proc.stdout + proc.stderr).strip().splitlines()[-1] if (proc.stdout or proc.stderr) else ""
        except subprocess.TimeoutExpired:
            ok = False
            tail = f"timeout after {args.timeout}s"
        results.append((test.name, ok, time.time() - t0, tail[:160]))
        print(f"{'PASS' if ok else 'FAIL'} {test.name} ({results[-1][2]:.1f}s) {results[-1][3]}")
    node_ok = True
    node_tail = ""
    if (ROOT / "index.js").exists():
        try:
            proc = subprocess.run(["node", "--check", "index.js"], cwd=str(ROOT),
                                  capture_output=True, text=True, timeout=60)
            node_ok = proc.returncode == 0
            node_tail = (proc.stderr or proc.stdout).strip()[-160:]
        except Exception as exc:  # noqa: BLE001
            node_ok = False
            node_tail = repr(exc)
        print(f"{'PASS' if node_ok else 'FAIL'} node --check index.js {node_tail}")
    failed = [name for name, ok, _sec, _tail in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed; "
          f"sidecar_tests={len(results)}; "
          f"node_check={'ok' if node_ok else 'failed'}; {time.time() - started:.1f}s")
    return 0 if not failed and node_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
