# 多客户端适配器与声音/关系生命周期

## 适配器契约

LAAP 侧车是模型无关的 JSONL 进程。任何客户端（DSH、dsh-go、桌面端、机器人）
按同一顺序使用它：

1. 启动 sidecar（`--state-dir` 指向用户拥有的状态目录，`--model-id/--session-id` 仅做帧元数据）；
2. 调 `self_packet` 取 `laap.packet.v1` 醒来包——`lines` 包含醒来核对、声音内核、
   关系、未完成承诺/意图、连续性；`render_self_packet()` 可直接变成模型上下文；
3. 用户消息 → `perceive`；需要记忆时 → `recall`（自动记忆激活/工作记忆也会更新）；
4. 一轮结束 → `reflect`；承诺 → `commit` / `close`；新记忆 → `remember`；
5. 退出 → `shutdown`（写 sleep 帧）。

参考客户端：[`sidecar/laap_adapter.py`](../sidecar/laap_adapter.py)
（`LaapSidecarClient`：`ping/state/self_packet/perceive/recall/remember/reflect/
commit/close_commitment/stream/self_kernel/prompt_from_packet/close`，
支持 `with` 上下文，不依赖 DSH）。

DSH 仍是其中一个适配器：它通过 Cordis 插件调用同一批 sidecar op，并注入
`state` 中与 `self_packet` 同源的身份/声音/关系/动力学/神经系统字段。

## 声音生命周期

- 契约（称呼/节奏/语气/原则/避免项）在 `identity_kernel.json`，digest 固定；
  修改只能走 `self_kernel update_voice`（用户/受信适配器级，不注册成 Agent 工具）。
- 样本库 `voice/exemplars.jsonl`：用户认可的表达通过
  `self_kernel voice_exemplar` 加入（去重、封顶 100）；不自动抓取所有模型回复。
  DSH 插件目前只有 `user/message` 事件，因此自动采集“助手回复样本”留给后续
  宿主 hook；现在由用户/适配器显式批准。
- `check_style` 是离线启发式检查（模板化表达、禁用项、过长、表情过多），
  宿主有生成后 hook 时可调用并决定是否重生成；LAAP 自身不调用模型重写。

## 关系生命周期

- boot：从最早证据对齐 `relationship_since`、修 bond 时钟、同步 bond 阶段/
  亲密度/互动次数/里程碑（去重）。
- 真实互动事件：
  - `commit` → `relationship_kernel.add_event("promise", ...)`；
  - `close_commitment` → `promise_kept` / `promise_dropped` / `promise_closed`；
  - 用户明确设置 → `self_kernel relationship_event`（preference/boundary/repair…）；
  - 不凭模型猜测写亲密，不补造被历史 bug 清掉的数据。
- 关系摘要通过 `state.relationship_kernel`、`self_packet`、boot 与 prompt 注入。

## 模型切换与安全

- boot 只比较近期帧最后一个非空 `model_id`；不同则 `model_switched`；身份/声音/
  关系 digest 不因模型或客户端参数改变。
- 输入感知、记忆写入、召回、动力学广播、工作记忆、意识流帧都会脱敏常见
  token/API key（`laap_redact.py`）；旧的原始记忆库仍可能在硬化阶段清理。
