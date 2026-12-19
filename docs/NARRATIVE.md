# 自我叙事 v1 与元认知门（v0.17.0）

## 叙事引擎（`laap.narrative.v1`）

`sidecar/laap_narrative.py` 把意识流帧变成**可追溯的章节**，而不是让模型自报“我最近做了什么”：

- 输入：新的意识流帧（排除 `summary` 与 `dynamics.cycle` 帧）、当前未完成承诺、
  半起意图。
- 触发：`reflect` 后若新帧 ≥6 自动尝试；`narrative` op（`action=build/force`）
  强制；启动/睡眠时只在不小于阈值时生成，避免产生只有睡眠帧的空章节。
- 章节内容：
  - `title`（第 N 章 · 日期范围）、`summary`（用户对话次数、行动成功/独立核验、
    反思次数、最近话题、未完成事项、涉及模型）；
  - `evidence.frame_seqs`（来源帧序号，可回溯）、`first/last_seq/ts`；
  - `open_loops`（未完成承诺/意图）；
  - `source="deterministic"` —— 当前不调用模型润色，避免自述污染事实。
- 持久化：`narrative.json`（最多 20 章）；章节生成后追加一条 `summary` 意识流帧
  （`meta.chapter_id` / frame_range）。
- 注入：`state.narrative_engine`、`self_packet`（“我的上一章”）、boot line
  （“上一章：…”）、prompt 注入「我的自传章节」。
- 边界：叙事是确定性摘要，不是深度学习/世界模型；模型润色、合并相似章节、
  矛盾事实处理留待后续，并且润色必须带模型来源、不能覆盖证据。

## 元认知门（行动前）

`laap_dynamics.metacognitive_gate(decision, last_cycle)`：

- 当最近一轮动力学处于 `recover_or_verify`、`uncertain=true` 或注意置信度
  0 < conf < 0.35 时：
  - `allow` → 降级为 `verify_first`（先小步验证）；
  - `confirm` / `refuse` 不被软化（安全优先，不因不确定而放行）。
- `sidecar.decide()` 接入该门；降级时写 `metacognition.gate` 意识流帧并附原因。
- 这是把注意/身体/记忆置信真正接入行动门控的第一步；判断规则透明、可测试。
- 局限：仍是规则门控，不是学习得到的元认知；未覆盖所有工具调用路径。

## 测试

```bash
python sidecar/test_narrative.py
```

覆盖：章节构建/过滤/证据/承诺/持久化、元认知门降级与不软化、sidecar
perceive→commit→reflect→narrative→restart 的 boot 章节连续性。
