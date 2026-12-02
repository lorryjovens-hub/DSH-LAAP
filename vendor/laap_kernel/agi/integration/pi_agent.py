"""A body backed by the PI coding agent (`@mariozechner/pi-coding-agent`).

The adapter speaks PI's documented RPC mode: Pi runs as a long-lived child
process and the two sides exchange strict LF-delimited JSONL records. Nothing
here talks to a model directly -- the kernel governs a *capability*, the body
runs the agent, and every effect comes back as an ``Observation``.

Design points that matter in production:

* stdout is protocol-only. Diagnostics stay on stderr, which is drained so the
  child can never block on a full pipe.
* Records are split on ``\\n`` only, never with a generic line reader that also
  splits on U+2028/U+2029 inside JSON strings.
* Every command carries an id and is matched to its ``response``; a prompt is
  only complete when ``agent_settled`` arrives (or the response says the prompt
  was handled without a run).
* A timeout kills the child and leaves a *transient* failure; the next action
  starts a fresh process. A crash is reported as a connection failure.
* One lock serializes calls: one PI process serves one kernel, never two turns
  interleaved.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from laap_kernel.agi.embodiment.protocol import Action, Capability, Observation
from laap_kernel.agi.errors import ConfigError

__all__ = [
    "PiAgentBody",
    "PiCommandError",
    "PiError",
    "PiProcessError",
    "PiProtocolError",
    "PiRpcClient",
    "PiTimeout",
]

_EOF = object()


class PiError(RuntimeError):
    """Base class for adapter failures."""


class PiProtocolError(PiError):
    """The child wrote something that is not a JSON record, or a malformed response."""


class PiProcessError(PiError, ConnectionError):
    """The child exited while a command was outstanding."""


class PiTimeout(PiError, TimeoutError):
    """The command deadline passed; the child was killed."""


class PiCommandError(PiError):
    """Pi answered ``success: false`` for a command."""


def _read_records(stream: Any, sink: queue.Queue[Any]) -> None:
    """Read stdout as bytes and split strictly on LF. The only reader thread."""
    try:
        while True:
            line = stream.readline()
            if not line:
                break
            text = line.decode("utf-8", errors="replace").rstrip("\r\n")
            if not text:
                continue
            try:
                sink.put(json.loads(text))
            except json.JSONDecodeError as exc:
                sink.put(PiProtocolError(f"pi wrote a non-JSON record: {exc}: {text[:120]!r}"))
    finally:
        sink.put(_EOF)


class PiRpcClient:
    """A minimal, dependency-free client for ``pi --mode rpc``."""

    def __init__(
        self,
        command: Optional[Sequence[str]] = None,
        *,
        cwd: Optional[str] = None,
        session_dir: Optional[str] = None,
        extra_args: Sequence[str] = (),
        env: Optional[Dict[str, str]] = None,
    ) -> None:
        self.command = list(command or ["pi", "--mode", "rpc"])
        self.cwd = str(cwd) if cwd else None
        self.session_dir = str(session_dir) if session_dir else None
        self.extra_args = list(extra_args)
        self.env = dict(env or {})
        self._process: Optional[subprocess.Popen[bytes]] = None
        self._records: queue.Queue[Any] = queue.Queue()
        self._reader: Optional[threading.Thread] = None
        self._stderr: List[str] = []
        self._lock = threading.RLock()
        self._next_id = 0

    # -- process ------------------------------------------------------------
    def _args(self) -> List[str]:
        args = list(self.command)
        if "--mode" not in args and "-mode" not in args:
            args += ["--mode", "rpc"]
        if self.session_dir:
            args += ["--session-dir", self.session_dir]
        else:
            args += ["--no-session"]
        return args + self.extra_args

    def start(self) -> None:
        """Start the child if it is not already running."""
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                return
            if self._process is not None:
                self._discard()
            binary = self.command[0]
            if shutil.which(binary) is None and not Path(binary).exists():
                raise ConfigError(f"PI coding agent not found: {binary!r} (install @mariozechner/pi-coding-agent)")
            merged = dict(os.environ)
            merged.update(self.env)
            self._records = queue.Queue()
            self._stderr = []
            try:
                process = subprocess.Popen(
                    self._args(),
                    cwd=self.cwd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=merged,
                )
            except OSError as exc:
                raise ConfigError(f"cannot start the PI coding agent: {exc}") from exc
            assert process.stdout is not None
            self._process = process
            self._reader = threading.Thread(target=_read_records, args=(process.stdout, self._records), daemon=True)
            self._reader.start()
            threading.Thread(target=self._drain_stderr, args=(process,), daemon=True).start()

    def _drain_stderr(self, process: subprocess.Popen[bytes]) -> None:
        stream = process.stderr
        if stream is None:
            return
        try:
            for line in stream:
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    del self._stderr[:-40]
                    self._stderr.append(text[:300])
        finally:
            stream.close()

    def _discard(self) -> None:
        process = self._process
        self._process = None
        if process is not None and process.poll() is None:
            with contextlib.suppress(OSError):
                process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                process.wait(timeout=5)

    def close(self, *, timeout: float = 10.0) -> None:
        """Close stdin and give Pi time for an orderly shutdown, then kill it."""
        with self._lock:
            process = self._process
            self._process = None
            if process is None:
                return
            with contextlib.suppress(OSError):
                if process.stdin is not None:
                    process.stdin.close()
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._discard_process(process)
            if process.stderr is not None:
                with contextlib.suppress(OSError):
                    process.stderr.close()

    @staticmethod
    def _discard_process(process: subprocess.Popen[bytes]) -> None:
        try:
            process.terminate()
            process.wait(timeout=3)
        except (subprocess.TimeoutExpired, OSError):
            with contextlib.suppress(OSError):
                process.kill()

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def stderr_tail(self) -> str:
        """Last stderr lines, for diagnostics only (never parsed as protocol)."""
        return "\n".join(self._stderr[-5:])

    # -- commands -----------------------------------------------------------
    def _write(self, record: Dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise PiProcessError("the PI coding agent is not running")
        try:
            process.stdin.write(json.dumps(record, ensure_ascii=False).encode("utf-8") + b"\n")
            process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise PiProcessError(f"pi closed stdin: {exc}") from exc

    def send(
        self,
        record: Dict[str, Any],
        *,
        timeout: float = 120.0,
        wait_for: Optional[str] = "agent_settled",
    ) -> Dict[str, Any]:
        """Send one command and read until its response (and ``wait_for``) arrive."""
        with self._lock:
            self.start()
            self._next_id += 1
            request_id = f"req-{self._next_id}"
            record = {"id": request_id, **record}
            self._write(record)
            deadline = time.monotonic() + max(float(timeout), 0.001)
            response: Optional[Dict[str, Any]] = None
            settled = wait_for is None
            records: List[Dict[str, Any]] = []
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._discard()
                    raise PiTimeout(f"pi did not answer {record.get('type')!r} within {timeout:.2f}s")
                try:
                    item = self._records.get(timeout=remaining)
                except queue.Empty:
                    self._discard()
                    raise PiTimeout(f"pi did not answer {record.get('type')!r} within {timeout:.2f}s") from None
                if item is _EOF:
                    code = self._process.poll() if self._process is not None else None
                    self._process = None
                    raise PiProcessError(f"pi exited (code {code}) while handling {record.get('type')!r}")
                if isinstance(item, PiProtocolError):
                    self._discard()
                    raise item
                if item.get("type") == "response" and item.get("id") in (request_id, None):
                    response = item
                    if not item.get("success"):
                        error = str(item.get("error", "pi command failed"))
                        self._discard()
                        raise PiCommandError(error)
                    if item.get("id") is None:
                        self._discard()
                        raise PiProtocolError(str(item.get("error", "malformed command")))
                    if wait_for and (item.get("data") or {}).get("disposition") == "handled":
                        settled = True
                else:
                    records.append(item)
                if wait_for and item.get("type") == wait_for:
                    settled = True
                if response is not None and settled:
                    return {"response": response, "records": records}

    def prompt(self, message: str, *, timeout: float = 120.0) -> Dict[str, Any]:
        """Run one prompt to ``agent_settled`` and return the text plus tool activity."""
        if not isinstance(message, str) or not message.strip():
            raise PiCommandError("a prompt must be a non-empty string")
        result = self.send({"type": "prompt", "message": message}, timeout=timeout)
        text_parts: List[str] = []
        tool_calls: List[str] = []
        for item in result["records"]:
            kind = item.get("type")
            update = item.get("assistantMessageEvent") or {}
            if kind == "message_update" and update.get("type") == "text_delta":
                text_parts.append(str(update.get("delta", "")))
            elif kind in ("tool_execution_start", "tool_call"):
                name = item.get("toolName") or item.get("name") or (item.get("tool") or {}).get("name")
                if name:
                    tool_calls.append(str(name))
        return {"response": result["response"], "text": "".join(text_parts), "tool_calls": tool_calls}

    def get_state(self, *, timeout: float = 30.0) -> Dict[str, Any]:
        result = self.send({"type": "get_state"}, timeout=timeout, wait_for=None)
        return dict(result["response"].get("data") or {})

    def __enter__(self) -> PiRpcClient:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class PiAgentBody:
    """A code-writing body: PI does the editing, the kernel keeps the authority.

    Two capabilities are exposed. ``pi.prompt`` is a user-level, irreversible
    action (it may change files in the attached workspace); ``pi.inspect`` is a
    cheap system-level read of the agent's own state. Both return an
    ``Observation`` and never raise: failures are typed by transience so the
    recovery policy can retry what is retryable and stop what is not.
    """

    MAX_TEXT = 8000

    def __init__(
        self,
        name: str = "pi",
        *,
        cwd: Optional[str] = None,
        client: Optional[PiRpcClient] = None,
        command: Optional[Sequence[str]] = None,
        session_dir: Optional[str] = None,
        extra_args: Sequence[str] = (),
        timeout: float = 180.0,
        env: Optional[Dict[str, str]] = None,
    ) -> None:
        self.name = name
        self.timeout = max(float(timeout), 1.0)
        self._client = client or PiRpcClient(
            command=command, cwd=cwd, session_dir=session_dir, extra_args=extra_args, env=env
        )
        self._owned = client is None
        self._lock = threading.RLock()
        self._caps = [
            Capability(
                name="pi.prompt",
                description="Run a coding task with the PI coding agent in the attached workspace",
                risk=0.45,
                reversible=False,
                cost=0.5,
                latency_s=self.timeout,
                authorization="user",
                effects={"files_changed": True, "command_output": True},
                body=name,
            ),
            Capability(
                name="pi.inspect",
                description="Read the coding agent's session state",
                risk=0.05,
                reversible=True,
                cost=0.02,
                latency_s=30.0,
                authorization="system",
                effects={"reads_state": True},
                body=name,
            ),
        ]

    def capabilities(self) -> List[Capability]:
        return list(self._caps)

    def capability(self, name: str) -> Optional[Capability]:
        return next((cap for cap in self._caps if cap.name == name), None)

    def execute(self, action: Action) -> Observation:
        try:
            with self._lock:
                if action.capability == "pi.prompt":
                    return self._prompt(action)
                if action.capability == "pi.inspect":
                    state = self._client.get_state()
                    return Observation(True, {"state": state}, action_id=action.action_id, body=self.name)
                return Observation(
                    False, error=f"unknown capability {action.capability!r}", action_id=action.action_id, body=self.name
                )
        except PiTimeout as exc:
            return Observation(False, error=str(exc), action_id=action.action_id, transient=True, body=self.name)
        except PiProcessError as exc:
            return Observation(False, error=str(exc), action_id=action.action_id, transient=True, body=self.name)
        except (PiCommandError, PiProtocolError, ConfigError) as exc:
            return Observation(False, error=str(exc), action_id=action.action_id, body=self.name)
        except Exception as exc:  # a body must not take the kernel down
            return Observation(False, error=f"{type(exc).__name__}: {exc}", action_id=action.action_id, body=self.name)

    def _prompt(self, action: Action) -> Observation:
        arguments = action.arguments or {}
        message = arguments.get("prompt", arguments.get("message"))
        if not isinstance(message, str) or not message.strip():
            return Observation(
                False, error="pi.prompt needs a non-empty 'prompt' string", action_id=action.action_id, body=self.name
            )
        result = self._client.prompt(message, timeout=self.timeout)
        text = str(result.get("text", ""))
        if len(text) > self.MAX_TEXT:
            text = text[: self.MAX_TEXT] + f"… (truncated, {len(text)} chars)"
        return Observation(
            True,
            {
                "text": text,
                "tool_calls": list(result.get("tool_calls") or []),
                "disposition": (result.get("response", {}).get("data") or {}).get("disposition"),
                "cwd": self._client.cwd,
            },
            action_id=action.action_id,
            body=self.name,
        )

    def health(self) -> Dict[str, Any]:
        return {"ok": True, "running": self._client.running, "stderr": self._client.stderr_tail()[-300:]}

    def probe(self, action_id: str, body: str = "") -> Optional[str]:
        return None

    def close(self) -> None:
        if self._owned:
            self._client.close()
