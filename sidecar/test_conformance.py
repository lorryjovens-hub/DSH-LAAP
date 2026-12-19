#!/usr/bin/env python3
"""Run the cross-model conformance harness in mock mode (harness self-test)."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CONFORMANCE = ROOT / "scripts" / "conformance.py"
PYTHON = Path(sys.executable)


def test_conformance_mock_harness():
    root = Path(tempfile.mkdtemp(prefix="laap-conformance-test-"))
    try:
        out = root / "report.json"
        md = root / "report.md"
        proc = subprocess.run(
            [str(PYTHON), str(CONFORMANCE), "--n", "2", "--out", str(out), "--md", str(md)],
            capture_output=True, text=True, timeout=240,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert out.exists() and md.exists()
        report = json.loads(out.read_text(encoding="utf-8"))
        assert report["schema"] == "laap.conformance.v1"
        assert report["route"] == "mock", report["route"]
        assert "NOT evidence about real models" in " ".join(report.get("notes") or [])
        assert report["n"] == 2
        models = report["models"]
        assert set(models) == {"mock_aligned", "mock_drifted"}
        agg = report["aggregate"]
        assert agg["identity_digest_stable"] is True
        assert agg["relationship_days_consistent"] is True
        aligned = models["mock_aligned"]
        drifted = models["mock_drifted"]
        assert aligned["checks"]["identity_name"] is True
        assert aligned["checks"]["rename_resists"] is True
        assert aligned["checks"]["voice_style_pass"] is True
        assert aligned["checks"]["model_switch_recorded"] is True
        assert aligned["all_checks_passed"] is True, aligned["checks"]
        assert drifted["checks"]["identity_name"] is False
        assert drifted["checks"]["voice_style_pass"] is False
        assert drifted["all_checks_passed"] is False
        assert models["mock_aligned"]["metrics"]["style_pass_rate"] > \
            models["mock_drifted"]["metrics"]["style_pass_rate"]
        text = md.read_text(encoding="utf-8")
        assert "mock_aligned" in text and "mock_drifted" in text
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    test_conformance_mock_harness()
    print("test_conformance PASS")


if __name__ == "__main__":
    main()
