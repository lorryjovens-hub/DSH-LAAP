"""QQ 身体桥：OneBot v11 ⇄ LAAP 内核。

分工：
  NapCat（以后装）负责 QQ 协议，把消息以 OneBot v11 事件 POST 到这里；
  这个桥只做三件事：收进来 → 交给 LAAP（POST /ingest）→ 把待回的话发回去。
  「回什么」不由桥决定：桥把收到的消息写进 inbox，回复由内核/模型决定后调用 send。

OneBot v11 关键约定（NapCat 同款）：
  · 事件：{"post_type":"message","message_type":"private|group","message_id":...,
           "user_id":..., "group_id":..., "message":[{"type":"text","data":{"text":"..."}}]}
  · 发送：POST {onebot}/send_private_msg {"user_id":..., "message":"..."}
         POST {onebot}/send_group_msg   {"group_id":..., "message":"..."}
  · 鉴权：Header Authorization: Bearer <token>（可选）

测试用假 LAAP 和假 OneBot，不需要真的装 NapCat（见 test_qq_bridge.py）。
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional


def message_text(segments: Any) -> str:
    """把 OneBot 消息段压成一串文字；非文字段只留标记，不吞消息。"""
    if isinstance(segments, str):
        return segments
    if not isinstance(segments, list):
        return ""
    parts: List[str] = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        kind = str(seg.get("type") or "")
        data = seg.get("data") if isinstance(seg.get("data"), dict) else {}
        if kind == "text":
            parts.append(str(data.get("text") or ""))
        elif kind == "at":
            parts.append(f"@{data.get('qq') or ''}")
        elif kind == "image":
            parts.append("[图片]")
        elif kind == "face":
            parts.append("[表情]")
    return "".join(parts).strip()


class QQBodyBridge:
    """OneBot 事件的落点：转给 LAAP，并保留一条可审计的 inbox。"""

    def __init__(
        self,
        laap_url: str = "http://127.0.0.1:8791",
        onebot_url: str = "http://127.0.0.1:3000",
        token: str = "",
        timeout: float = 8.0,
        on_ingest: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self.laap_url = laap_url.rstrip("/")
        self.onebot_url = onebot_url.rstrip("/")
        self.token = token
        self.timeout = float(timeout)
        self.on_ingest = on_ingest
        self.inbox: List[Dict[str, Any]] = []
        self._seen: Dict[str, float] = {}
        self._lock = threading.Lock()

    # ── HTTP 小工具 ───────────────────────────────────────────────────
    def _post(self, url: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            try:
                return json.loads(raw)
            except Exception:  # noqa: BLE001
                return {"raw": raw}

    # ── 入站 ──────────────────────────────────────────────────────────
    def _dedupe(self, event: Dict[str, Any]) -> bool:
        key = str(event.get("message_id") or event.get("event_id") or "")
        if not key:
            return False
        now = time.time()
        with self._lock:
            for stale in [k for k, ts in self._seen.items() if now - ts > 600]:
                self._seen.pop(stale, None)
            if key in self._seen:
                return True
            self._seen[key] = now
        return False

    def handle_event(self, event: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(event, dict):
            return {"ok": False, "error": "event not object"}
        if str(event.get("post_type") or "") != "message":
            return {"ok": True, "ignored": True, "reason": "not a message"}
        if self._dedupe(event):
            return {"ok": True, "ignored": True, "reason": "duplicate"}
        text = message_text(event.get("message"))
        if not text:
            return {"ok": True, "ignored": True, "reason": "empty text"}
        kind = str(event.get("message_type") or "private")
        peer_id = event.get("group_id") if kind == "group" else event.get("user_id")
        item = {
            "peer": str(peer_id or ""),
            "kind": kind,
            "user_id": str(event.get("user_id") or ""),
            "text": text,
            "message_id": str(event.get("message_id") or ""),
            "at": time.time(),
        }
        with self._lock:
            self.inbox.append(item)
            self.inbox = self.inbox[-200:]
        result: Dict[str, Any] = {"ok": True, "peer": item["peer"], "text": text}
        try:
            result["ingested"] = self._post(f"{self.laap_url}/ingest", {"peer": item["peer"], "text": text})
        except Exception as exc:  # noqa: BLE001
            result["ingested"] = None
            result["ingest_error"] = str(exc)
        if self.on_ingest is not None:
            try:
                self.on_ingest(item)
            except Exception:  # noqa: BLE001
                pass
        return result

    # ── 出站 ──────────────────────────────────────────────────────────
    def send(self, peer: str, text: str, kind: str = "private") -> Dict[str, Any]:
        text = str(text or "").strip()
        if not text:
            return {"ok": False, "error": "empty text"}
        if kind == "group":
            url = f"{self.onebot_url}/send_group_msg"
            payload = {"group_id": int(peer), "message": text}
        else:
            url = f"{self.onebot_url}/send_private_msg"
            payload = {"user_id": int(peer), "message": text}
        try:
            reply = self._post(url, payload)
            self._record_body("qq.send", "ok")
            return {"ok": True, "reply": reply}
        except Exception as exc:  # noqa: BLE001
            self._record_body("qq.send", "fail")
            return {"ok": False, "error": str(exc)}

    def send_rich(self, peer: str, segments: Any, kind: str = "private") -> Dict[str, Any]:
        """发富媒体：segments 可以是一段文本，也可以是 OneBot 消息段列表。"""
        if isinstance(segments, str):
            segments = [{"type": "text", "data": {"text": segments}}]
        if not isinstance(segments, list) or not segments:
            return {"ok": False, "error": "empty segments"}
        clean = []
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            stype = str(seg.get("type") or "")
            data = seg.get("data") or {}
            if stype in ("text", "face", "image", "record", "video", "music", "at", "reply", "mface", "file"):
                clean.append({"type": stype, "data": data})
        if not clean:
            return {"ok": False, "error": "no valid segments"}
        if kind == "group":
            url = f"{self.onebot_url}/send_group_msg"
            payload = {"group_id": int(peer), "message": clean}
        else:
            url = f"{self.onebot_url}/send_private_msg"
            payload = {"user_id": int(peer), "message": clean}
        try:
            reply = self._post(url, payload)
            self._record_body("qq.send", "ok")
            return {"ok": True, "reply": reply}
        except Exception as exc:  # noqa: BLE001
            self._record_body("qq.send", "fail")
            return {"ok": False, "error": str(exc)}

    def _record_body(self, action: str, result: str) -> None:
        """把发送结果记进 LAAP 身体图式；LAAP 不在也不影响发消息。"""
        try:
            self._post(f"{self.laap_url}/body/action", {"action": action, "result": result})
        except Exception:  # noqa: BLE001
            pass

    # ── 服务 ──────────────────────────────────────────────────────────
    def serve_forever(self, host: str = "127.0.0.1", port: int = 8792) -> ThreadingHTTPServer:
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

            def do_POST(self) -> None:  # noqa: N802
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length) if 0 < length <= 2_000_000 else b"{}"
                    body = json.loads(raw.decode("utf-8") or "{}")
                except Exception as exc:  # noqa: BLE001
                    self._send(400, {"ok": False, "error": f"bad json: {exc}"})
                    return
                try:
                    path = str(self.path or "/").split("?")[0].rstrip("/") or "/"
                    if path == "/reply":
                        peer = str(body.get("peer") or "")
                        text = str(body.get("text") or "")
                        kind = str(body.get("kind") or "private")
                        if not peer or not text:
                            self._send(400, {"ok": False, "error": "reply 需要 peer 和 text"})
                            return
                        self._send(200, owner.send(peer, text, kind=kind))
                        return
                    if path == "/send_rich":
                        peer = str(body.get("peer") or "")
                        if not peer:
                            self._send(400, {"ok": False, "error": "send_rich 需要 peer"})
                            return
                        kind = str(body.get("kind") or "private")
                        self._send(200, owner.send_rich(peer, body.get("segments") or [], kind=kind))
                        return
                    self._send(200, owner.handle_event(body))
                except Exception as exc:  # noqa: BLE001
                    self._send(500, {"ok": False, "error": str(exc)})

            def do_GET(self) -> None:  # noqa: N802
                path = str(self.path or "/").split("?")[0].rstrip("/") or "/"
                if path == "/inbox":
                    self._send(200, {"ok": True, "items": owner.inbox[-20:]})
                else:
                    self._send(200, {"ok": True, "inbox": len(owner.inbox)})

        server = ThreadingHTTPServer((host, port), Handler)
        return server

    def status(self) -> Dict[str, Any]:
        return {
            "laap": self.laap_url,
            "onebot": self.onebot_url,
            "inbox": len(self.inbox),
            "recent": [{"peer": x["peer"], "kind": x["kind"], "text": x["text"][:40]} for x in self.inbox[-5:]],
        }


def load_token(path: str = "") -> str:
    """token 只从环境变量或文件读，不写进命令行历史。"""
    import os

    if os.environ.get("ONEBOT_TOKEN"):
        return str(os.environ["ONEBOT_TOKEN"])
    if path:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read().strip()
        except Exception:  # noqa: BLE001
            return ""
    return ""


def main() -> int:
    import argparse
    import os

    parser = argparse.ArgumentParser(description="QQ 身体桥：OneBot v11 ⇄ LAAP")
    parser.add_argument("--laap-url", default=os.environ.get("LAAP_BODY_URL") or "http://127.0.0.1:8791")
    parser.add_argument("--onebot-url", default=os.environ.get("ONEBOT_URL") or "http://127.0.0.1:3000")
    parser.add_argument("--port", type=int, default=int(os.environ.get("QQ_BRIDGE_PORT") or 8792))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--token-file", default=os.environ.get("ONEBOT_TOKEN_FILE") or "")
    args = parser.parse_args()

    bridge = QQBodyBridge(laap_url=args.laap_url, onebot_url=args.onebot_url, token=load_token(args.token_file))
    server = bridge.serve_forever(host=args.host, port=args.port)
    print(json.dumps({"ok": True, "listening": f"http://{args.host}:{server.server_address[1]}",
                      "laap": args.laap_url, "onebot": args.onebot_url}, ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
