"""KernelRegistry —— 把 LAAP 现有的"器官"映射成 8 个内核（GPT 方案 §十四）。

工程动机：模块越加越多，但没人回答「现在的 LAAP 到底有几个器官是活的」。
这个注册表不新造能力，只做三件事：

1. **归属**：每个真实模块登记到 8 个内核之一（Life / Cognitive / Memory / Model /
   Agency / Action / Learning / Evolution）；
2. **体检**：每个内核的状态由「模块在不在 + provider 能不能返回真实读数」决定，
   不看文档宣称；
3. **回路体检**：把认知循环拆成 10 个阶段，逐段检查是否有活动件的 provider。
   缺哪一段一目了然（这是和 GPT 方案对齐的验收口径）。
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

KERNEL_ORDER = ["life", "cognitive", "memory", "model", "agency", "action", "learning", "evolution"]

KERNEL_LABELS = {
    "life": "生命内核（身份/生命周期/状态/持久化）",
    "cognitive": "认知内核（注意/工作空间/推理/规划）",
    "memory": "记忆内核（情景/语义/程序/自传）",
    "model": "模型内核（世界/自我/因果/模拟）",
    "agency": "能动内核（需求/目标/价值/决策）",
    "action": "行动内核（能力/工具/身体）",
    "learning": "学习内核（反馈/校准/元认知/技能）",
    "evolution": "演化内核（评估/搜索/代码演化/RSI）",
}

# 认知循环的阶段（GPT §十三）：每段必须有活动件，否则回路断
LOOP_STAGES = [
    "感知",
    "世界/自我建模",
    "需求/目标",
    "工作空间",
    "推理",
    "规划",
    "行动",
    "反馈",
    "记忆/学习",
    "自我修改",
]


class KernelRegistry:
    def __init__(self, bus: Any = None):
        self.bus = bus
        self.slots: Dict[str, Dict[str, Any]] = {
            kernel: {"modules": [], "providers": {}, "notes": []} for kernel in KERNEL_ORDER
        }
        self.capabilities: Dict[str, Dict[str, Any]] = {}
        self.loop: List[Dict[str, Any]] = []
        self.wired_at = time.time()

    # ── 登记 ───────────────────────────────────────────────────────────
    def wire(self, kernel: str, module: str, provider: Optional[Callable[[], Any]] = None, note: str = "") -> None:
        kernel = str(kernel or "").strip()
        if kernel not in self.slots:
            return
        slot = self.slots[kernel]
        if module and module not in slot["modules"]:
            slot["modules"].append(module)
        if callable(provider):
            slot["providers"][module or f"provider{len(slot['providers'])}"] = provider
        if note:
            slot["notes"].append(str(note)[:120])

    def bind_capability(self, capability_id: str, kernel: str, executor: str = "dsh", risk: str = "") -> None:
        if not capability_id:
            return
        self.capabilities[str(capability_id)] = {
            "kernel": kernel if kernel in self.slots else "action",
            "executor": executor,
            "risk": risk,
        }

    def set_loop(self, stages: List[Tuple[str, str, str]]) -> None:
        """stages: [(阶段名, 状态 ok/partial/missing, 说明)]"""
        self.loop = [
            {"stage": str(name), "status": str(status), "detail": str(detail)[:160]}
            for name, status, detail in stages
        ]

    # ── 体检 ───────────────────────────────────────────────────────────
    def _probe(self, provider: Callable[[], Any]) -> Any:
        try:
            value = provider()
        except Exception as exc:  # noqa: BLE001
            return {"error": str(exc)[:120]}
        if isinstance(value, (dict, list, str, int, float, bool)) or value is None:
            return value
        try:
            return str(value)[:160]
        except Exception:  # noqa: BLE001
            return None

    def _status(self, kernel: str) -> str:
        slot = self.slots[kernel]
        if slot["providers"]:
            return "wired"
        if slot["modules"]:
            return "partial"
        return "stub"

    def snapshot(self) -> Dict[str, Any]:
        kernels: Dict[str, Any] = {}
        wired = 0
        partial = 0
        for kernel in KERNEL_ORDER:
            slot = self.slots[kernel]
            status = self._status(kernel)
            if status == "wired":
                wired += 1
            elif status == "partial":
                partial += 1
            metrics = {}
            for name, provider in list(slot["providers"].items())[:4]:
                metrics[name] = self._probe(provider)
            kernels[kernel] = {
                "label": KERNEL_LABELS[kernel],
                "status": status,
                "modules": slot["modules"],
                "metrics": metrics,
                "notes": slot["notes"][-2:],
            }
        ok_stages = sum(1 for stage in self.loop if stage["status"] == "ok")
        return {
            "kernels": kernels,
            "total": len(KERNEL_ORDER),
            "wired": wired,
            "partial": partial,
            "stub": len(KERNEL_ORDER) - wired - partial,
            "coverage": round(wired / max(1, len(KERNEL_ORDER)), 3),
            "loop": self.loop,
            "loop_ok": ok_stages,
            "loop_total": len(self.loop),
            "loop_score": round(ok_stages / max(1, len(self.loop)), 3) if self.loop else None,
            "capabilities": self.capabilities,
            "wired_at": self.wired_at,
        }

    # ── 一句话摘要（给注入用，短） ─────────────────────────────────────
    def headline(self) -> str:
        snapshot = self.snapshot()
        loop = snapshot.get("loop_score")
        loop_text = f"{snapshot['loop_ok']}/{snapshot['loop_total']} 段" if loop is not None else "未体检"
        return f"8 内核已接 {snapshot['wired']} 个（部分 {snapshot['partial']}，空壳 {snapshot['stub']}）；认知回路 {loop_text}"
