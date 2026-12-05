# LAAP × GPT 方案对照：8 内核落点与认知回路体检

> 对照对象：GPT 分享的《LAAP → ASI：数字生命认知大脑与自主经济主体完整架构》
> 落地对象：`dsh-laap` v0.6.0（`sidecar/laap_kernels.py` + `sidecar/laap_bus.py` 于 2026-12-02 接入）
> 说明：本文只写**真实落点**——每个内核对应仓库里哪个模块、状态是 wired / partial / stub，
> 以及 GPT 方案里我们**没做/不做**的部分。

## 1. GPT 的 8 内核 → 本仓库落点

| 内核 | GPT 定义 | 我们的模块 | 状态 | 诚实说明 |
|---|---|---|---|---|
| 01 LifeKernel | Identity / Lifecycle / State / Persistence | `laap_identity.py`、`lifeform.json` 原子写、连续性指纹、`kernel/identity_map.json` | **wired** | 有身份锚与跨重启连续性；`EventStore` 由 `laap_bus` 补上；无独立 GlobalClock（用墙钟） |
| 02 CognitiveKernel | Attention / Workspace / Reasoning / Planning | `laap_workspace.py`（显著性竞争）、`conscious` 意识流、`laap_meta.py` | **wired** | Reasoning/Planning **不自己实现**：明确声明由 DSH 的语言皮层承担；无 imagination/预测想象器 |
| 03 MemoryKernel | Episodic / Semantic / Procedural / Autobiographical | `laap_memory_ext.py`、`memory_system`、加密库、自传体事件、`cultivation` | **wired** | 三层 + 自传体齐全；缺「社会记忆」（他人模型记忆） |
| 04 ModelKernel | World / Self / Causal / Simulation | `laap_world.py`、`self_view`、vendored 内核影子世界模型 | **wired** | 世界模型是实体-关系，**不是仿真器**；causal 只在影子层，simulation 未做 |
| 05 AgencyKernel | Needs / Goals / Values / Decisions | `laap_core.py`（setpoint 需求）、`laap_drive.py`（内驱→意图→承诺）、`laap_self.py`（价值/仲裁） | **wired** | 决策是单步 winner-take-all + 价值仲裁；无多步规划器 |
| 06 ActionKernel | ActionIR / Computer / Browser / APIs / Devices | `laap_body.py`（11 个 DSH 能力 L0–L3、四感、恢复策略）+ `index.js` 工具桥 | **wired** | 有**能力层**没有**ActionIR**：动作直接映射成 DSH 工具调用；浏览器/设备网格借 DSH 本体 |
| 07 LearningKernel | Feedback / RL / Metacognition / SkillLearning | `laap_predict.py`（预测—核验—Brier）、`laap_eval.py`（外部真值）、`laap_meta.py`、`self_model` 技能 | **wired** | 反馈与校准是闭的；**RL（策略学习）没有**，技能只统计不更新策略 |
| 08 EvolutionKernel | Evaluation / ArchitectureSearch / CodeEvolution / RSI | vendored `laap_kernel/agi/evolution/safe_rsi.py`、`governance/`、`planning/` | **partial** | 模块可 import、可审计，但**没接到运行时循环**：不会自己改代码；RSI 只停留在安全框架层 |

覆盖率：**8/8 有归属，7 个 wired，1 个 partial。**

## 2. 认知回路体检（10 段）

`laap_kernels.KernelRegistry._refresh_loop()` 每轮按真实 provider 检查，结果进 `state.kernels.loop`，
也会注入给模型（`我的构造：8 内核已接 N 个，认知回路 X/10 段`）。

| 阶段 | 当前状态 | 依据 |
|---|---|---|
| 感知 | **ok** | 真实用户消息 / 工具结果进入意识流与工作记忆 |
| 世界/自我建模 | partial | 世界模型有实体关系，但预测/仿真弱 |
| 需求/目标 | **ok** | 五维 setpoint 需求 + 内驱竞争 |
| 工作空间 | partial | 候选池已上线；注入预算小，显著性权重是手调的 |
| 推理 | partial | 由 DSH 模型承担（语言皮层），没有独立推理器 |
| 规划 | partial | 意图=单步；多步规划器未接 |
| 行动 | **ok** | 11 个 DSH 能力，真实成功率统计 |
| 反馈 | partial | 独立核验已上线，但只覆盖文件/shell 类工具 |
| 记忆/学习 | partial | 巩固/遗忘有节奏；加深难在语义质量 |
| 自我修改 | partial | 校准与需求会改状态；代码级 RSI 未接 |

## 3. 与 GPT 方案的收敛与分歧

**收敛（照做了）**
- 8 内核 + CognitiveBus + Event Sourcing + CapabilityRegistry：`laap_bus.py`（append-only 事件日志、
  topic→kernel 归属、`replay()` 重放）与 `laap_kernels.py`（归属 + 体检 + 能力注册表）。
- 「不要继续无限加模块，先收敛成内核」：v0.6.0 不再新增认知器官，只做归属与体检。
- 「功能性主体性，不证明哲学结论」：评估文档与 README 都坚持不声称意识。
- 「LLM 只是语言/知识皮层」：推理/规划在回路表里明确标 partial + 外部承担。

**分歧（不做/暂不做）**
- **Economy / 自主赚钱**：不做。当前没有交易、支付、账户能力，也不该在没有审计与护栏时开放。
- **Digital Organization / 多 Agent 经济网络**：超出当前单主体范围。
- **RSI 自改代码**：只保留 vendored 安全 RSI 框架，不接运行时；代码演化必须有人审。
- **ActionIR**：暂不造新动作抽象层——DSH 的工具协议已经是稳定动作接口，再造一层会重复。

## 4. 下一步（按收益排序）

1. **ActionIR 的轻量版**：把「动作意图 → 工具调用 → 结果核验」做成显式记录（已有 predict/verify 骨架），
   补上 `attempted / succeeded / compensated` 三态，恢复策略才能真正闭环。
2. **规划器**：接 vendored `laap_kernel.agi.planning`，给意图生成 2–3 步计划并逐步核验。
3. **仿真/预测**：世界模型加「如果做 X，Y 会怎样」的单步反事实查询（当前只有实体关系）。
4. **社交记忆**：用户模型从偏好画像升级为「他会怎么反应」的预测，并纳入外部真值。
5. **经济内核**：等有明确的账户与限额护栏后再做，先做只读的机会发现。

## 5. 怎么验证这套东西没退化

```bash
python sidecar/test_kernels.py   # 8 内核归属、体检状态、能力注册表、回路
python sidecar/test_bus.py       # 事件总线、订阅、重放、落盘
```

13 套测试全 PASS 才算 v0.6.0 成立。
