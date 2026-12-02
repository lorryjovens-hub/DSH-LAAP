"""Model adapters: the language model is an organ, not the kernel.

A ``ModelAdapter`` is the only way a language model enters the system. The
kernel runs with ``NullModel`` when none is configured; swapping the model is
an owner-authorized ``MODEL_SWITCH`` event that changes ``embodiment["model"]``
and nothing else -- identity, memory and goals stay where they are.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable
from urllib.parse import urlsplit

from laap_kernel.agi.errors import ConfigError

__all__ = [
    "CallableModel",
    "ModelAdapter",
    "ModelHTTPError",
    "NullModel",
    "OpenAICompatibleModel",
    "PromptPlanner",
]


def _close(chunk: str) -> Optional[str]:
    """Append what a truncated array is missing, or ``None`` where an item is incomplete.

    Brackets quoted inside a string do not count. An item that stops inside a
    string, after its key or after its colon is incomplete: it is refused here,
    so that only items that arrived whole are ever executed.
    """
    closers: List[str] = []
    in_string = False
    escaped = False
    previous = ""  # last structural character seen outside of strings
    for char in chunk:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
                previous = '"'
            continue
        if char == '"':
            in_string = True
            continue
        if char == "[":
            closers.append("]")
        elif char == "{":
            closers.append("}")
        elif char in "]}" and closers:
            closers.pop()
        if not char.isspace():
            previous = char
    if in_string or previous == ":":
        return None  # cut inside a string (a value, or a key whose colon never came), or after a colon
    body = chunk.rstrip()
    while body.endswith(","):
        body = body[:-1].rstrip()
    return body + "".join(reversed(closers))


def _complete_items(chunk: str) -> Optional[str]:
    """``chunk`` up to the last item that was finished inside the outermost array, or ``None``."""
    depth = 0
    in_string = False
    escaped = False
    cut = None
    for index, char in enumerate(chunk):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        elif char == "," and depth == 1:
            cut = index
    return chunk[:cut] if cut is not None else None


def _usable(data: Any) -> Optional[List[Dict[str, Any]]]:
    """The steps in a parsed answer, or ``None`` when the answer is not an array of objects."""
    if not isinstance(data, list):
        return None
    return [item for item in data if isinstance(item, dict) and item.get("capability")]


@runtime_checkable
class ModelAdapter(Protocol):
    """Minimum interface the kernel expects from a language model."""

    name: str

    def complete(self, prompt: str, *, system: str = "", temperature: float = 0.2, max_tokens: int = 512) -> str:
        """Return the model's text for ``prompt``."""

    def describe(self) -> Dict[str, Any]:
        """Identity of the organ: provider, model id, version and limits."""


class NullModel:
    """Deterministic no-op model: answers with an empty string, never fails."""

    name = "null"

    def complete(self, prompt: str, *, system: str = "", temperature: float = 0.2, max_tokens: int = 512) -> str:
        return ""

    def describe(self) -> Dict[str, Any]:
        return {"name": "null", "provider": "none", "model": "null", "note": "no language model configured"}


class CallableModel:
    """Wrap a ``prompt -> str`` callable (a local model, an HTTP client, a stub)."""

    def __init__(
        self, fn: Callable[[str], str], *, name: str = "callable", description: Optional[Dict[str, Any]] = None
    ) -> None:
        self.name = name
        self._fn = fn
        self._description = dict(description or {})
        self.calls = 0
        self.failures = 0

    def complete(self, prompt: str, *, system: str = "", temperature: float = 0.2, max_tokens: int = 512) -> str:
        self.calls += 1
        try:
            return str(self._fn(prompt))
        except Exception:
            self.failures += 1
            raise

    def describe(self) -> Dict[str, Any]:
        return {"name": self.name, "provider": "callable", **self._description}


class ModelHTTPError(RuntimeError):
    """The provider answered with an error status or an unusable body."""

    def __init__(self, message: str, *, status: int = 0, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body[:500]


class OpenAICompatibleModel:
    """Any provider that speaks the OpenAI chat-completions shape.

    No SDK and no vendor lock-in: one HTTP POST, a timeout, bounded retries for
    429/5xx/transient network errors, and a plain-text answer. The API key is
    read from the environment by default and is never written into the event
    log, ``describe()`` or an error message.
    """

    RETRY_STATUS = frozenset({408, 429, 500, 502, 503, 504})

    def __init__(
        self,
        model: str,
        *,
        base_url: str = "https://api.openai.com/v1",
        api_key: Optional[str] = None,
        api_key_env: str = "OPENAI_API_KEY",
        timeout: float = 60.0,
        max_retries: int = 2,
        backoff: float = 0.5,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> None:
        name = str(model or "").strip()
        if not name:
            raise ConfigError("model id must not be empty")
        parts = urlsplit(str(base_url or ""))
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ConfigError(f"base_url must be an absolute http(s) URL, got {base_url!r}")
        if not 0 <= int(max_retries) <= 5:
            raise ConfigError("max_retries must be between 0 and 5")
        if float(timeout) <= 0:
            raise ConfigError("timeout must be positive")
        self.name = "openai-compatible"
        self.model = name
        self.base_url = str(base_url).rstrip("/")
        self.timeout = float(timeout)
        self.max_retries = int(max_retries)
        self.backoff = max(float(backoff), 0.0)
        self.api_key_env = api_key_env
        self._api_key = api_key
        self._extra_headers = dict(extra_headers or {})
        self.calls = 0
        self.failures = 0

    def _key(self) -> str:
        key = self._api_key if self._api_key is not None else os.environ.get(self.api_key_env, "")
        if not key:
            raise ConfigError(f"no API key: set {self.api_key_env} or pass api_key=")
        return key

    def _post(self, payload: Dict[str, Any], key: str) -> Dict[str, Any]:
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {key}",
                **self._extra_headers,
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise ModelHTTPError(f"provider returned non-JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ModelHTTPError("provider returned a non-object body")
        return data

    def complete(self, prompt: str, *, system: str = "", temperature: float = 0.2, max_tokens: int = 512) -> str:
        key = self._key()
        messages: List[Dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": str(system)})
        messages.append({"role": "user", "content": str(prompt)})
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
        }
        self.calls += 1
        last_error = ""
        for attempt in range(self.max_retries + 1):
            try:
                data = self._post(payload, key)
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")[:500]
                last_error = f"HTTP {exc.code}: {body}"
                if exc.code in self.RETRY_STATUS and attempt < self.max_retries:
                    time.sleep(self.backoff * (2**attempt))
                    continue
                self.failures += 1
                raise ModelHTTPError(f"provider error {last_error}", status=exc.code, body=body) from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                last_error = f"network error: {exc}"
                if attempt < self.max_retries:
                    time.sleep(self.backoff * (2**attempt))
                    continue
                self.failures += 1
                raise ModelHTTPError(last_error) from exc
            choices = data.get("choices")
            if not isinstance(choices, list) or not choices:
                self.failures += 1
                raise ModelHTTPError("provider returned no choices")
            message = (choices[0] or {}).get("message") if isinstance(choices[0], dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, str):
                self.failures += 1
                raise ModelHTTPError("provider returned no text content")
            return content
        self.failures += 1
        raise ModelHTTPError(last_error or "provider failed")

    def describe(self) -> Dict[str, Any]:
        parts = urlsplit(self.base_url)
        return {
            "name": self.name,
            "provider": self.name,
            "model": self.model,
            "base_url": f"{parts.scheme}://{parts.netloc}",
            "timeout_s": self.timeout,
            "max_retries": self.max_retries,
        }


@dataclass
class PromptPlanner:
    """Turns a ``ModelAdapter`` into the ``llm_planner`` callable the planner accepts.

    The model is asked for a JSON array of steps. The answer is parsed
    defensively (a fenced or truncated answer is recovered when possible); an
    unparsable answer returns ``None`` so the heuristic planner takes over.
    """

    model: Any
    max_tokens: int = 512
    temperature: float = 0.2
    attempts: List[str] = field(default_factory=list)

    def __call__(self, goal: Dict[str, Any], capabilities: List[str]) -> Optional[List[Dict[str, Any]]]:
        system = (
            "You plan short action sequences for a cognitive kernel. "
            "Answer with a JSON array only. Each item is an object with keys "
            '"description" (string), "capability" (one of the allowed names), '
            '"arguments" (object), "expected_effects" (object), "risk" (number 0..1). '
            "Use at most 6 steps and never invent a capability."
        )
        prompt = json.dumps({"goal": goal, "capabilities": capabilities}, ensure_ascii=False)
        answer = self.model.complete(prompt, system=system, temperature=self.temperature, max_tokens=self.max_tokens)
        steps = self.parse(answer)
        self.attempts.append(answer[:2000])
        return steps

    @staticmethod
    def parse(answer: str) -> Optional[List[Dict[str, Any]]]:
        """Parse the model's answer defensively; ``None`` means "let the heuristic planner decide".

        A fenced answer, prose around the array and a truncated last item are all
        recovered: the items that arrived complete are kept. When the answer
        holds no array at all there is nothing to keep.
        """
        text = (answer or "").strip()
        fallback: Optional[List[Dict[str, Any]]] = None
        for start in [index for index, char in enumerate(text) if char == "["][:32]:
            end = text.rfind("]")
            tail = text[start:]
            whole = tail[: end - start + 1] if end > start else ""
            for candidate in (whole, _close(tail), _close(_complete_items(tail) or "")):
                if not candidate:
                    continue
                try:
                    data = json.loads(candidate)
                except ValueError:
                    continue
                steps = _usable(data)
                if steps:
                    return steps
                if steps is not None and fallback is None:
                    fallback = steps  # an array with no usable step: worth reporting, if nothing better turns up
                break
        return fallback
