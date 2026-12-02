#!/usr/bin/env python3
"""五项体检指标 —— 从 ~/.laap/lifeform.json 读现状，算不出来的如实标「样本不足」。

用法：
  /root/workspace/.venv-laap/bin/python scripts/metrics.py [--state /path/to/lifeform.json]

指标（对应 LAAP-BRAIN-ARCH-v2.md 第 4 节）：
  1. 连续性  —— 是否有身份锚 + 自传摘要 + 连续性指纹
  2. 主动性  —— 历史里 surfaced / committed 的次数（每 100 轮的频率只能从 turns 粗算）
  3. 记忆    —— 巩固次数、自动概念数、遗忘数
  4. 校准    —— ECE / bias / verdict（样本 <5 时不可信）
  5. 主体性  —— 归因条数、拒绝/确认次数（来自价值观冲突记录）
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"读不到状态文件：{path} ({exc!r})", file=sys.stderr)
        raise SystemExit(2)


def pct(value: float) -> str:
    return f"{value * 100:.0f}%"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", default=str(Path.home() / ".laap" / "lifeform.json"))
    args = parser.parse_args()
    data = load(Path(args.state))

    turns = int(data.get("turns") or 0)
    drives = data.get("drives") or {}
    history = drives.get("history") or []
    commitments = drives.get("commitments") or []
    identity = data.get("identity") or {}
    self_view = data.get("self_view") or {}
    meta = data.get("meta") or {}
    world = data.get("world") or {}
    mem_ext = data.get("memory_ext") or {}
    core = data.get("core") or {}
    bond = data.get("bond") or {}

    surfaced = [h for h in history if h.get("kind") == "surfaced"]
    committed = [h for h in history if h.get("kind") == "committed"]
    closed = [h for h in history if h.get("kind") == "closed"]

    print("=== LAAP 体检 ===")
    mood = core.get("mood") or core.get("emotion") or "—"
    print(f"轮次 {turns} | 状态版本 v{data.get('version')} | 心情 {mood} | 需求 {core.get('needs')}")
    print()

    # 1 连续性
    anchor = identity.get("anchor") or (identity.get("origin") or {}).get("issuer") or ""
    story = self_view.get("story") or self_view.get("story_digest") or ""
    continuity_ok = bool(anchor) and bool(story)
    print(f"[1] 连续性：{'OK' if continuity_ok else '不足（还缺自传摘要或身份锚）'}")
    print(f"    身份锚：{anchor or '无'}  指纹 {identity.get('anchor_fingerprint') or '无'}")
    print(f"    自传摘要：{story[:80] or '空'}")
    print()

    # 2 主动性
    per100 = (len(surfaced) / turns * 100) if turns else 0.0
    print(f"[2] 主动性：冒出意图 {len(surfaced)} 次 / 承诺 {len(committed)} 次 / 结掉 {len(closed)} 次")
    print(f"    每 100 轮意图频率：{per100:.1f}（目标 1–5，过高即骚扰）")
    print()

    # 3 记忆
    auto_concepts = mem_ext.get("auto_concepts") or []
    print(f"[3] 记忆：巩固 {mem_ext.get('consolidation_count', 0)} 次 / 自动概念 {len(auto_concepts)} 个 / 遗忘 {mem_ext.get('forgotten_count', 0)} 条")
    wm = data.get("working_memory") or []
    print(f"    工作记忆 {len(wm)} 条：{'；'.join(str(i.get('content', ''))[:30] for i in wm[-3:]) or '空'}")
    print()

    # 4 校准
    cal = self_view.get("calibration") or {}
    samples = int(cal.get("samples") or 0)
    print(f"[4] 校准：样本 {samples} | ECE {cal.get('ece')} | bias {cal.get('bias')} | {cal.get('verdict')}")
    if samples < 5:
        print("    样本不足，结论不可信（引擎要求 ≥5 条置信记录）")
    print()

    # 5 主体性
    attributions = len(self_view.get("attributions") or [])
    violations = self_view.get("value_violations") or []
    biases = meta.get("recent_biases") or []
    print(f"[5] 主体性：归因记录 {attributions} 条 | 价值观冲突 {len(violations)} 次 | 偏差片段 {len(biases)} 次")
    print(f"    价值观优先级：{self_view.get('values') or '—'}")
    print(f"    偏差倾向：{meta.get('bias_line') or '暂无'}")
    print()

    print(f"世界模型：{world.get('entities', world.get('entity_count', 0))} 实体 / {world.get('relations', 0)} 关系")
    print(f"羁绊：{(bond.get('last_miss') or {}).get('text') or '（还没到想你的程度）'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
