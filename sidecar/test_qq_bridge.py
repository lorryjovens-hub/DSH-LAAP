"""QQ 身体桥测试：假 LAAP + 假 OneBot，不需要真的装 NapCat。"""

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from qq_body_bridge import QQBodyBridge, message_text


def fake_server(capture):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode() or "{}")
            capture.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
            raw = json.dumps({"status": "ok", "echo": body}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_message_text():
    assert message_text("直接是字符串") == "直接是字符串"
    assert message_text([{"type": "text", "data": {"text": "你好"}}, {"type": "image", "data": {}}]) == "你好[图片]"
    assert message_text([]) == ""
    print("text parse ok")


def test_private_ingest_and_send():
    laap_hits, onebot_hits = [], []
    laap = fake_server(laap_hits)
    onebot = fake_server(onebot_hits)
    bridge = QQBodyBridge(
        laap_url=f"http://127.0.0.1:{laap.server_address[1]}",
        onebot_url=f"http://127.0.0.1:{onebot.server_address[1]}",
        token="secret-token",
    )
    try:
        event = {
            "post_type": "message",
            "message_type": "private",
            "message_id": 1001,
            "user_id": 3572375055,
            "message": [{"type": "text", "data": {"text": "你现在感觉如何"}}],
        }
        res = bridge.handle_event(event)
        assert res["ok"] and res["peer"] == "3572375055"
        assert laap_hits[0]["path"] == "/ingest"
        assert laap_hits[0]["body"] == {"peer": "3572375055", "text": "你现在感觉如何"}
        assert laap_hits[0]["auth"] == "Bearer secret-token"

        # 重复消息不重复进内核
        again = bridge.handle_event(event)
        assert again["ignored"] is True and len(laap_hits) == 1

        sent = bridge.send("3572375055", "我还好，刚在长身体。")
        assert sent["ok"] is True
        assert onebot_hits[0]["path"] == "/send_private_msg"
        assert onebot_hits[0]["body"] == {"user_id": 3572375055, "message": "我还好，刚在长身体。"}

        assert bridge.status()["inbox"] == 1
        assert any(h["path"] == "/body/action" and h["body"]["result"] == "ok" for h in laap_hits), laap_hits
        print("private ingest+send ok")
    finally:
        laap.shutdown()
        onebot.shutdown()


def test_group_routing_and_filters():
    onebot_hits = []
    onebot = fake_server(onebot_hits)
    bridge = QQBodyBridge(laap_url="http://127.0.0.1:9", onebot_url=f"http://127.0.0.1:{onebot.server_address[1]}")
    try:
        group = {
            "post_type": "message",
            "message_type": "group",
            "message_id": 2002,
            "group_id": 888888,
            "user_id": 10001,
            "message": [{"type": "at", "data": {"qq": "3572375055"}}, {"type": "text", "data": {"text": " 在吗"}}],
        }
        res = bridge.handle_event(group)
        assert res["peer"] == "888888", res
        assert res["text"] == "@3572375055 在吗"

        sent = bridge.send("888888", "在。", kind="group")
        assert sent["ok"] is True
        assert onebot_hits[0]["path"] == "/send_group_msg"
        assert onebot_hits[0]["body"] == {"group_id": 888888, "message": "在。"}

        # 非消息事件、空消息、空文本都不算
        assert bridge.handle_event({"post_type": "notice"})["ignored"] is True
        assert bridge.handle_event({"post_type": "message", "message_id": 3, "message": []})["ignored"] is True
        print("group routing ok")
    finally:
        onebot.shutdown()


def test_http_endpoint():
    bridge = QQBodyBridge(laap_url="http://127.0.0.1:9")
    srv = bridge.serve_forever(port=0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        event = {"post_type": "message", "message_type": "private", "message_id": 7, "user_id": 1,
                 "message": [{"type": "text", "data": {"text": "hi"}}]}
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/", data=json.dumps(event).encode(), method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode())
        # LAAP 不可达也不该丢消息：ingest 失败有记录，inbox 仍然收下
        assert data["ok"] is True and data["peer"] == "1", data
        assert bridge.inbox[-1]["text"] == "hi"
        assert "ingest_error" in data
        print("http endpoint ok")
    finally:
        srv.shutdown()


def test_inbox_and_reply_endpoints():
    onebot_hits = []
    onebot = fake_server(onebot_hits)
    bridge = QQBodyBridge(laap_url="http://127.0.0.1:9", onebot_url=f"http://127.0.0.1:{onebot.server_address[1]}")
    srv = bridge.serve_forever(port=0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        event = {"post_type": "message", "message_type": "private", "message_id": 11, "user_id": 3572375055,
                 "message": [{"type": "text", "data": {"text": "在吗"}}]}
        req = urllib.request.Request(f"http://127.0.0.1:{port}/", data=json.dumps(event).encode(),
                                     method="POST", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/inbox", timeout=5) as resp:
            inbox = json.loads(resp.read().decode())
        assert inbox["items"][-1]["text"] == "在吗", inbox

        reply = json.dumps({"peer": "3572375055", "text": "在的"}).encode()
        req2 = urllib.request.Request(f"http://127.0.0.1:{port}/reply", data=reply,
                                      method="POST", headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req2, timeout=5) as resp:
            out = json.loads(resp.read().decode())
        assert out["ok"] is True
        assert onebot_hits[-1]["path"] == "/send_private_msg"
        print("inbox+reply endpoints ok")
    finally:
        srv.shutdown()
        onebot.shutdown()


if __name__ == "__main__":
    test_message_text()
    test_private_ingest_and_send()
    test_group_routing_and_filters()
    test_http_endpoint()
    test_inbox_and_reply_endpoints()
    print("QQ-BRIDGE ALL PASS")
