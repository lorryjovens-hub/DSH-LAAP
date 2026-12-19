#!/usr/bin/env python3
"""Offline memory probe / retrieval evaluation (Recall@k, MRR) on a state copy.

Copies the state directory to a temporary location (never writes the live state),
spawns a private sidecar on the copy, runs `recall` queries, and prints per-query
ranks or matching results. Example:
  python scripts/memory_eval.py --state-dir ~/.laap --k 5
  python scripts/memory_eval.py --state-dir ~/.laap --query "人设和记忆"
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
SIDECAR = ROOT / "sidecar"
for path in (str(SIDECAR),):
    if path not in sys.path:
        sys.path.insert(0, path)

from laap_memory_eval import evaluate_queries, parse_qa_lines  # noqa: E402

LAAP_ROOT = Path(os.environ.get("LAAP_ROOT", "/root/workspace/laap-AGI"))
CLIENT_ROOT = Path(os.environ.get("LAAP_CLIENT_ROOT", "/root/workspace/laap-client-core"))
DEFAULT_PYTHON = Path(os.environ.get("LAAP_PYTHON", "/root/workspace/.venv-laap/bin/python"))


def spawn_recall(state_copy: Path, queries: List[str], k: int, passphrase: str) -> Dict[str, Any]:
    requests: List[Dict[str, Any]] = []
    for index, query in enumerate(queries, start=1):
        requests.append({"id": index, "op": "recall", "params": {"query": query, "limit": k}})
    requests.append({"id": 999999, "op": "shutdown", "params": {}})
    env = dict(os.environ)
    env.update({"LAAP_BODY_PORT": "0", "PYTHONUNBUFFERED": "1"})
    proc = subprocess.run(
        [str(DEFAULT_PYTHON), str(SIDECAR / "laap_sidecar.py"),
         "--root", str(LAAP_ROOT), "--state-dir", str(state_copy),
         "--name", "LAAP", "--archetype", "deepseek", "--origin", "laap-AGI",
         "--client-root", str(CLIENT_ROOT), "--vault-passphrase", passphrase,
         "--model-id", "memory-eval"],
        input="".join(json.dumps(r, ensure_ascii=False) + "\n" for r in requests),
        capture_output=True, text=True, timeout=240, env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"sidecar exit {proc.returncode}: {proc.stderr[-800:]}")
    responses: Dict[int, Dict[str, Any]] = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(item, dict) and isinstance(item.get("id"), int):
            responses[item["id"]] = item
    out: Dict[str, Any] = {}
    for index, query in enumerate(queries, start=1):
        response = responses.get(index)
        if not response or not response.get("ok"):
            raise RuntimeError(f"recall failed for {query!r}: {response}")
        out[query] = response.get("data") or {}
    return out


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--state-dir", default=str(Path.home() / ".laap"))
    parser.add_argument("--qa", default=str(ROOT / "scripts" / "memory_eval_qa.jsonl"))
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--query", default="", help="probe one query instead of evaluating")
    parser.add_argument("--passphrase", default=os.environ.get("LAAP_VAULT_PASSPHRASE", "laap-local"))
    parser.add_argument("--report", default="")
    parser.add_argument("--keep-copy", action="store_true")
    args = parser.parse_args(argv)
    source = Path(args.state_dir).expanduser().resolve()
    if not source.exists():
        print(json.dumps({"error": f"state dir not found: {source}"}, ensure_ascii=False))
        return 1
    temp = Path(tempfile.mkdtemp(prefix="laap-memory-eval-"))
    copy = temp / "state"
    try:
        shutil.copytree(source, copy, symlinks=True,
                        ignore=shutil.ignore_patterns("backups", "*.tmp", "lifeform.v01.bak.*"))
        if args.query:
            data = spawn_recall(copy, [args.query], args.k, args.passphrase)
            result = data[args.query]
            rows = result.get("results") or []
            print(f"query: {args.query}")
            print(f"confidence: {result.get('memory_confidence')} uncertain: {result.get('uncertain')} "
                  f"reconstructed: {result.get('reconstructed')}")
            for index, item in enumerate(rows, start=1):
                print(f"{index}. [{item.get('kind')}] score={item.get('score')} "
                      f"{str(item.get('text') or '')[:180]}")
            if args.report:
                Path(args.report).write_text(json.dumps(
                    {"query": args.query, **result}, ensure_ascii=False, indent=2), encoding="utf-8")
            return 0
        qa = parse_qa_lines(Path(args.qa).read_text(encoding="utf-8").splitlines())
        if not qa:
            print(json.dumps({"error": "empty QA set"}, ensure_ascii=False))
            return 1
        queries = [row["query"] for row in qa]
        data = spawn_recall(copy, queries, args.k, args.passphrase)
        report = evaluate_queries(
            lambda query: (data.get(query) or {}).get("results") or [], qa, k=args.k)
        report["state_dir"] = str(source)
        report["evaluated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        report["note"] = "deterministic retrieval on an offline state copy; no model call"
        print(f"Recall@{args.k}={report['recall_at_k']}  MRR={report['mrr']}  n={report['n']}")
        for row in report["rows"]:
            mark = "HIT" if row["hit"] else "MISS"
            print(f"  {mark} rank={row['rank']}  {row['query'][:60]}")
        if args.report:
            Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                         encoding="utf-8")
            print(f"report: {args.report}")
        return 0 if report["hits"] == report["n"] else 2
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"error": repr(exc)}, ensure_ascii=False))
        return 1
    finally:
        if args.keep_copy:
            print(f"state copy kept: {copy}")
        else:
            shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
