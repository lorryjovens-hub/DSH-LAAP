"""CognitiveBus —— 8 内核之间的统一事件总线 + 事件溯源（GPT 方案 §十四）。

为什么需要它：
现有 8 个"器官"（需求、自我、记忆、世界、身体、学习、演化、生命）各自跑各自的，
彼此只通过 sidecar 的方法调用串起来——能跑，但没有统一的「生命事件流」。
一旦要回答「这一轮她到底发生了什么」，只能翻 state 快照，不能重放。

这个总线补上三件事：
1. **Typed events**：所有事件带 kernel/topic/seq/payload，append-only 落盘；
2. **Fan-out**：订阅者按 topic 前缀收事件（学习内核订阅 learning.*，记忆内核订阅 memory.*）；
3. **Event sourcing**：``replay()`` 能重放最近 N 条，事故可回放、行为可审计。

设计上刻意保持"轻"：进程内同步分发、无网络、无锁（sidecar 单线程），
持久化失败绝不拖垮主流程。
"""
from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

# topic 前缀 → 负责的内核（用于审计「谁产生的事件」）
KERNEL_OF_TOPIC = {
    "life": "life",
    "perception": "cognitive",
    "cognitive": "cognitive",
    "agency": "agency",
    "action": "action",
    "memory": "memory",
    "model": "model",
    "learning": "learning",
    "evolution": "evolution",
}


def kernel_of(topic: str) -> str:
    prefix = str(topic or "").split(".", 1)[0]
    return KERNEL_OF_TOPIC.get(prefix, "life")


class CognitiveBus:
    """进程内事件总线 + append-only 事件日志。"""

    MAX_RECENT = 400

    def __init__(self, state_dir: Path, log_name: str = "events.jsonl"):
        self.dir = Path(state_dir) / "bus"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.dir / log_name
        self.seq = 0
        self.counts: Dict[str, int] = {}
        self.recent_events: Deque[Dict[str, Any]] = deque(maxlen=self.MAX_RECENT)
        self._subscribers: List[tuple[str, Callable[[Dict[str, Any]], Any]]] = []
        self._load()

    # ── 持久化 / 回放 ──────────────────────────────────────────────────
    def _load(self) -> None:
        try:
            if not self.log_path.exists():
                return
            lines = self.log_path.read_text(encoding="utf-8").splitlines()[-self.MAX_RECENT :]
            for line in lines:
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                self.recent_events.append(event)
                self.seq = max(self.seq, int(event.get("seq") or 0))
                self._count(event.get("topic", ""))
        except Exception:  # noqa: BLE001
            pass

    def _count(self, topic: str) -> None:
        if not topic:
            return
        self.counts[topic] = int(self.counts.get(topic) or 0) + 1

    def replay(self, limit: int = 20, topic_prefix: str = "") -> List[Dict[str, Any]]:
        items = list(self.recent_events)
        if topic_prefix:
            items = [item for item in items if str(item.get("topic") or "").startswith(topic_prefix)]
        return items[-int(limit) :]

    # ── 订阅 ───────────────────────────────────────────────────────────
    def subscribe(self, topic_prefix: str, handler: Callable[[Dict[str, Any]], Any]) -> Callable[[], None]:
        entry = (str(topic_prefix or ""), handler)
        self._subscribers.append(entry)

        def unsubscribe() -> None:
            try:
                self._subscribers.remove(entry)
            except ValueError:
                pass

        return unsubscribe

    # ── 发布 ───────────────────────────────────────────────────────────
    def publish(self, topic: str, payload: Optional[Dict[str, Any]] = None, kernel: str = "") -> Dict[str, Any]:
        topic = str(topic or "life.event")
        self.seq += 1
        event = {
            "seq": self.seq,
            "at": time.time(),
            "topic": topic,
            "kernel": kernel or kernel_of(topic),
            "payload": payload or {},
        }
        self._count(topic)
        self.recent_events.append(event)
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            pass
        for prefix, handler in list(self._subscribers):
            if topic.startswith(prefix):
                try:
                    handler(event)
                except Exception:  # noqa: BLE001
                    continue
        return event

    # ── 读数 ───────────────────────────────────────────────────────────
    def summary(self) -> Dict[str, Any]:
        by_kernel: Dict[str, int] = {}
        for topic, count in self.counts.items():
            target = kernel_of(topic)
            by_kernel[target] = by_kernel.get(target, 0) + int(count)
        last = self.recent_events[-1] if self.recent_events else None
        return {
            "seq": self.seq,
            "counts": dict(sorted(self.counts.items())),
            "by_kernel": dict(sorted(by_kernel.items())),
            "subscribers": len(self._subscribers),
            "last": {"topic": last.get("topic"), "at": last.get("at"), "seq": last.get("seq")} if last else None,
            "log": str(self.log_path),
        }
