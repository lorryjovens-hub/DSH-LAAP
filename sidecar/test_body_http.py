"""身体 HTTP 接口测试：路由、参数校验、回调接线。"""

import json
import urllib.request

from laap_body_http import BodyServer


def call(port, method, path, payload=None):
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode())


def test_routes():
    seen = {"ingested": [], "drifted": 0, "body": []}

    def ingest(peer, text):
        seen["ingested"].append((peer, text))
        return {"ok": True, "text": text}

    def drift():
        seen["drifted"] += 1
        return {"woke": True}

    def body_action(action, result):
        seen["body"].append((action, result))
        return {"action": action, "result": result}

    server = BodyServer(
        {
            "state": lambda: {"turns": 3, "mood": "neutral"},
            "intent": lambda: {"should_speak": False},
            "ingest": ingest,
            "drift": drift,
            "body_action": body_action,
        },
        port=0,
    )
    server.start()
    port = server.port_actual
    try:
        assert call(port, "GET", "/health")["alive"] is True
        state = call(port, "GET", "/state")["state"]
        assert state["turns"] == 3, state
        intent = call(port, "GET", "/intent")["intent"]
        assert intent["should_speak"] is False

        res = call(port, "POST", "/ingest", {"peer": "白山茶", "text": "你现在感觉如何"})
        assert res["ok"] is True and res["peer"] == "白山茶"
        assert seen["ingested"] == [("白山茶", "你现在感觉如何")], seen

        empty = call(port, "POST", "/ingest", {"text": "   "})
        assert empty["ok"] is False, "空文本不该进内核"

        tick = call(port, "POST", "/tick")
        assert tick["ok"] is True and seen["drifted"] == 1

        body = call(port, "POST", "/body/action", {"action": "刷抖音", "result": "fail"})
        assert body["ok"] is True and seen["body"] == [("刷抖音", "fail")]

        missing = call(port, "GET", "/nope")
        assert missing["ok"] is False
        print("body-http routes ok")
    finally:
        server.stop()


if __name__ == "__main__":
    test_routes()
    print("BODY-HTTP ALL PASS")
