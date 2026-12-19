"""Reference client adapter for a LAAP sidecar (no DSH dependency).

Any client/model adapter can use this to: start a sidecar, obtain the
model-agnostic waking packet (``laap.packet.v1``), feed perception/recall,
record reflections/commitments, and shut down cleanly. It is the reference
implementation behind the multi-client contract; DSH uses the same JSONL ops
through its own plugin but is not required for other clients.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional


class LaapSidecarError(RuntimeError):
    pass


class LaapSidecarClient:
    """Small synchronous JSONL client for the LAAP sidecar."""

    def __init__(self, state_dir: str | Path, *, root: str = "/root/workspace/laap-AGI",
                 client_root: str = "/root/workspace/laap-client-core",
                 model_id: str = "", session_id: str = "",
                 sidecar_path: Optional[str | Path] = None,
                 env: Optional[Dict[str, str]] = None):
        here = Path(__file__).resolve().parent
        self.sidecar = Path(sidecar_path) if sidecar_path else here / "laap_sidecar.py"
        cmd = [
            sys.executable, str(self.sidecar),
            "--root", str(root), "--state-dir", str(Path(state_dir).expanduser().resolve()),
            "--client-root", str(client_root),
            "--model-id", str(model_id or ""), "--session-id", str(session_id or ""),
        ]
        merged_env = dict(os.environ)
        merged_env.setdefault("LAAP_BODY_PORT", "0")
        if env:
            merged_env.update(env)
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, env=merged_env,
        )
        self._seq = 0
        self.model_id = model_id
        self.session_id = session_id

    # ── protocol ───────────────────────────────────────────────────────
    def request(self, op: str, params: Optional[Dict[str, Any]] = None) -> Any:
        if self.proc.poll() is not None:
            raise LaapSidecarError(f"sidecar exited with {self.proc.returncode}")
        self._seq += 1
        request: Dict[str, Any] = {"id": self._seq, "op": op}
        if params:
            request["params"] = params
        self.proc.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        if not line:
            raise LaapSidecarError(f"sidecar closed stdout (exit {self.proc.poll()})")
        response = json.loads(line)
        if not response.get("ok"):
            raise LaapSidecarError(str(response.get("error") or "sidecar error"))
        return response.get("data")

    def ping(self) -> Any:
        return self.request("ping")

    def state(self) -> Dict[str, Any]:
        return self.request("state")

    def self_packet(self) -> Dict[str, Any]:
        return self.request("self_packet")

    def perceive(self, text: str, role: str = "user", intensity: float = 0.6) -> Any:
        return self.request("perceive", {"text": text, "role": role, "intensity": intensity})

    def recall(self, query: str, limit: int = 5) -> Any:
        return self.request("recall", {"query": query, "limit": limit})

    def remember(self, **params: Any) -> Any:
        return self.request("remember", params)

    def reflect(self, output: str = "", success: bool = True, connection: bool = False) -> Any:
        return self.request("reflect", {"output": output, "success": success,
                                        "connection": connection})

    def commit(self, drive: str = "", summary: str = "", due: Any = "") -> Any:
        return self.request("commit", {"drive": drive, "summary": summary, "due": due})

    def close_commitment(self, commitment_id: str, outcome: str = "done", note: str = "") -> Any:
        return self.request("close", {"id": commitment_id, "outcome": outcome, "note": note})

    def stream(self, limit: int = 20, kinds: Optional[List[str]] = None) -> Any:
        params: Dict[str, Any] = {"limit": limit}
        if kinds:
            params["kinds"] = kinds
        return self.request("stream", params)

    def self_kernel(self, action: str, **params: Any) -> Any:
        return self.request("self_kernel", {"action": action, **params})

    def prompt_from_packet(self) -> str:
        packet = self.self_packet().get("packet") or {}
        return render_self_packet(packet)

    # ── lifecycle ──────────────────────────────────────────────────────
    def close(self, timeout: float = 30.0) -> int:
        try:
            if self.proc.poll() is None:
                try:
                    self.request("shutdown")
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self.proc.stdin.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    self.proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
        return int(self.proc.returncode or 0)

    def __enter__(self) -> "LaapSidecarClient":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


def render_self_packet(packet: Dict[str, Any]) -> str:
    """Render an adapter-facing prompt from a self_packet; includes identity lines."""
    packet = packet if isinstance(packet, dict) else {}
    lines = [str(line) for line in (packet.get("lines") or []) if str(line).strip()]
    boot = packet.get("boot") or {}
    if boot.get("model_switched"):
        switch = boot.get("model_switched") or {}
        line = (f"模型已从 {switch.get('from')} 切换到 {switch.get('to')}；"
                "身份/声音/关系由内核持有，不随模型改变")
        if line not in lines:
            lines.append(line)
    return "\n".join(lines)
