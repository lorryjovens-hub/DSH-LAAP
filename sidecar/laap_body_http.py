"""LAAP 身体接口：把「手机/外接模块」接到 LAAP 内核上的最小 HTTP 门。

设计目标（对应「整台手机是身体，LAAP 是意识」）：
  · 外部进程（NapCat、无障碍桥、B 站脚本、以后的视频流水线）不用理解 LAAP 的
    JSONL 协议，只要 HTTP 说话。
  · 只监听 127.0.0.1，不对外暴露；不做鉴权是因为它只在本机回环上。
  · 纯标准库，零依赖，可单测（见 test_body_http.py）。

路由：
  GET  /health            → 活着
  GET  /state             → 完整内在状态（laap_state 同款）
  GET  /intent            → 此刻想做什么（含目的通道候选）
  POST /ingest            → {"text": "...", "peer": "..."} 收进来一条消息
  POST /tick              → 推一次心跳（drift）
  POST /body/action       → {"action": "...", "result": "ok|fail"} 记录一次身体动作的结果
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional


class BodyServer:
    """把 HTTP 请求映射到 LAAP 的回调上。"""

    def __init__(self, callbacks: Dict[str, Callable[..., Any]], host: str = "127.0.0.1", port: int = 8791) -> None:
        self.callbacks = callbacks
        self.host = host
        self.port = int(port)
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    # ── 路由 ──────────────────────────────────────────────────────────
    def _route(self, method: str, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        path = path.split("?")[0].rstrip("/") or "/"
        if method == "GET" and path in ("/health", "/healthz"):
            return {"ok": True, "alive": True}
        if method == "GET" and path == "/state":
            state = self.callbacks.get("state")
            return {"ok": True, "state": state() if state else {}}
        if method == "GET" and path == "/intent":
            intent = self.callbacks.get("intent")
            return {"ok": True, "intent": intent() if intent else {}}
        if method == "POST" and path == "/ingest":
            text = str(payload.get("text") or "").strip()
            if not text:
                return {"ok": False, "error": "empty text"}
            peer = str(payload.get("peer") or "")
            ingest = self.callbacks.get("ingest")
            state = ingest(peer, text) if ingest else None
            return {"ok": True, "peer": peer, "state": state}
        if method == "POST" and path == "/tick":
            drift = self.callbacks.get("drift")
            return {"ok": True, "result": drift() if drift else None}
        if method == "POST" and path == "/purpose/dispatch":
            channel = str(payload.get("channel") or "")
            topic = str(payload.get("topic") or "")
            dispatch = self.callbacks.get("purpose_dispatch")
            if not channel:
                return {"ok": False, "error": "dispatch 需要 channel"}
            return {"ok": True, "dispatched": dispatch(channel, topic) if dispatch else None}
        if method == "POST" and path == "/purpose/resolve":
            item_id = str(payload.get("id") or "")
            accepted = bool(payload.get("accepted"))
            note = str(payload.get("note") or "")
            resolve = self.callbacks.get("purpose_resolve")
            if not item_id:
                return {"ok": False, "error": "resolve 需要 id"}
            return {"ok": True, "resolved": resolve(item_id, accepted, note) if resolve else None}
        if method == "POST" and path == "/body/action":
            action = str(payload.get("action") or "")
            result = str(payload.get("result") or "ok")
            record = self.callbacks.get("body_action")
            return {"ok": True, "recorded": record(action, result) if record else {"action": action, "result": result}}
        return {"ok": False, "error": f"not found: {method} {path}"}

    # ── 生命周期 ──────────────────────────────────────────────────────
    def start(self) -> bool:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
                return

            def _send(self, code: int, body: Dict[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _payload(self) -> Dict[str, Any]:
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    return {}
                if length <= 0 or length > 1_000_000:
                    return {}
                try:
                    data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    return data if isinstance(data, dict) else {}
                except Exception:  # noqa: BLE001
                    return {}

            def do_GET(self) -> None:  # noqa: N802
                try:
                    self._send(200, owner._route("GET", self.path, {}))
                except Exception as exc:  # noqa: BLE001
                    self._send(500, {"ok": False, "error": str(exc)})

            def do_POST(self) -> None:  # noqa: N802
                try:
                    self._send(200, owner._route("POST", self.path, self._payload()))
                except Exception as exc:  # noqa: BLE001
                    self._send(500, {"ok": False, "error": str(exc)})

        server = ThreadingHTTPServer((self.host, self.port), Handler)
        self._httpd = server
        thread = threading.Thread(target=server.serve_forever, name="laap-body-http", daemon=True)
        thread.start()
        self._thread = thread
        return True

    @property
    def port_actual(self) -> int:
        return int(self._httpd.server_address[1]) if self._httpd else 0

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def start_body_server(callbacks: Dict[str, Callable[..., Any]], host: str = "127.0.0.1", port: int = 8791) -> Optional[BodyServer]:
    """起服务；端口被占时返回 None，不打断主进程。"""
    try:
        server = BodyServer(callbacks, host=host, port=port)
        server.start()
        return server
    except Exception:  # noqa: BLE001
        return None
