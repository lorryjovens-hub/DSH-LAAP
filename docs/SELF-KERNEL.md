# 主体性内核 v1：Identity / Voice / Relationship + 统一醒来包

模型只是推理与表达层；这一层保存“换模型后仍然是谁、怎么说话、我们是什么关系”。

## 文件与 schema

| 文件 | schema | 内容 |
|---|---|---|
| `identity_kernel.json` | `laap.identity.v1` | name / archetype / origin / born_at / anchor / anchor_fingerprint / values / boundaries / voice / relationship_contract / model_policy / version / digest |
| `voice/exemplars.jsonl` | 逐行 `laap.voice.v1` 条目 | 用户认可的说话样本（text / context / source / at），去重，上限 100 |
| `relationship.json` | `laap.relationship.v1` | since / user_name / stage / closeness / interactions / events；`add_event` 支持 preference / boundary / promise / repair 等，事件去重并封顶 300 |

## IdentityKernel

- 首次启动由 persona、identity 锚、`laap_self.VALUES`、稳定边界/声音/关系契约创建；此后**不因 `--name/--anchor` 等启动参数覆盖**，只记 `mismatch`。
- 文件被手工改 → `tampered=true`、`error="digest mismatch"`，启动继续但 `identity_ok=false` 并告警，不静默重写。
- 唯一显式修改入口 `update_voice(patch)`：递增 version、重算 digest、落盘。没有把它注册成 Agent 工具；它属于用户/受信适配器操作。
- 价值观包含 `laap_self.VALUES` 的 id/name/weight/rule；边界是稳定内核边界（不冒充真实身体体验、不编造记忆/核验、不越权、不确定先声明），动态能力强弱仍由 self_view 另行表达。

## Voice

- `laap_voice.VoiceStore` 保存用户认可样本；`check_style(text, spec)` 只做启发式检查（模板化表达、禁用项、过长、表情过多），不调用模型、不自动重写；宿主支持时可在生成后调用。
- 声音契约（称呼、节奏、语气、原则、避免项）随 IdentityKernel digest 一起固定，启动注入与 `self_packet` 都带同一份。

## RelationshipKernel

- `since` 取最早可靠证据（已保存值、cultivation 首次相见、bond 首次相见），按包含首尾的日历天数统计，与成长 life_line 一致。
- 同步 bond 的阶段/亲密度/互动次数/里程碑（去重）；不伪造被历史重置 bug 丢掉的亲密度与互动数。
- 关系事件只来自真实互动、明确同步或用户显式 `relationship_event`；不靠模型猜测写亲密。

## 启动顺序与模型切换

固定顺序：`IdentityKernel → VoiceStore → 关系时钟修复 → RelationshipKernel → stream/gap/boot → 模型切换检测 → save`。缺失 bond/cultivation/voice 时降级并记日志，不阻断启动。

模型切换检测：取近期帧里最后一个非空 `model_id`；当前与历史都非空且不同 → boot 记 `model_switched: {from, to}` 并写入醒来行。`model_id/session_id` 只是帧元数据，不进入身份、声音、关系契约，也不改变相应 digest。空 model_id 不判切换。

## API

- sidecar `state` 暴露 `identity_kernel`、`voice`、`relationship_kernel`、`boot.model_switched`。
- `self_kernel` op：`summary` / `update_voice` / `voice_exemplar` / `check_style` / `relationship_event`。
- **`self_packet` op**（`laap.packet.v1`）：模型/客户端无关的统一醒来包——boot、identity 摘要、voice（spec/store/exemplars）、relationship 摘要、stream 摘要、state 摘要（needs/emotion/attention/pending/commitments）、model/session、`lines`。其他客户端/模型适配器直接读它，不再自行拼 prompt。
- DSH 插件目前通过 `state` 中同一批字段注入（声音内核行、身份 mismatch 告警、关系内核行、boot 行、stream 帧数）；`self_packet` 后续由适配器统一消费。
- 所有路径只读启动进程状态；测试不触碰 `~/.laap`。

## 测试

`python sidecar/test_self_kernel.py` 覆盖：Identity 创建/重载/mismatch/篡改/update_voice；VoiceStore 去重与 style check；Relationship 里程碑/事件去重与持久化；sidecar 集成 model-a → model-b 的 `model_switched`、身份 digest 不变、`self_kernel` 各 action 与 `self_packet` 内容。

## 边界

- 这是主体性内核 v1：保证身份/声音/关系契约稳定与可审计，不等于“模型换后行为一定完全一致”；真实跨模型探针仍需可用模型路由（当前 headless 登录阻塞）。
- 风格检查是启发式，尚未接入生成后重试；声音样本库目前靠用户/适配器提供，不会自动抓取所有回复。
- 历史关系亲密度/互动次数曾被重置 bug 影响，未补造；仅修复时钟与未来更新。
- 不宣称现象学意识；这里构建的是可持久化、可验证的连续性基础。
