# LAAP 内核接线方案（基于四份材料 + 本机实测）

> 2026-12-02。四份材料：论文《从六因子耦合到主体性认知内核》、LAAP-agi-0.2.0、Engineering-vNext、laap-4.0。
> 实测定论：**LAAP-agi-0.2.0 在 /root/workspace/.venv-laap（Py3.12.15，纯标准库）里可直接运行**，
> 已跑通 examples/minimal_runtime.py：建立身份、事件账本、生命史、检查点，输出 10 events / 2 ticks / 1 goal。

## 0. 材料定位

| 文件 | 性质 | 角色 |
|---|---|---|
| 3万字论文方案 | 设计源（六因子、CognitiveState、四实验、30个月路线） | 宪法：状态与不变量 |
| LAAP-agi-0.2.0 | 真代码：53 源文件/12k 行/1064 测试/94% 覆盖/零依赖 | **地基：权威认知内核** |
| Engineering-vNext | overlay 规范 + 5 阶段迁移 | 迁移手册 |
| laap-4.0 | 运行时外壳骨架（computer/mesh/economy/health），docs 占位 | 方向参考，非地基 |

## 1. 现状差距（dsh-laap vs 内核）

| 内核能力 | dsh-laap 现状 | 0.2.0 落点 |
|---|---|---|
| 单一状态源 | sidecar 自造 JSON | kernel/state.py |
| 单一转移门 | 无 | kernel/transition.py |
| 事件溯源 | 无 | kernel/store.py |
| 身份账本 | 字符串 anchor | subjectivity/identity.py |
| 治理 L0/L1/L2 | 无 | governance/safety_kernel.py |
| 安全 RSI | 无 | evolution/safe_rsi.py |

## 2. 分层目标

```
模型器官 N/S（DSH 自己的 LLM，可换）
  └ Subjectivity G：identity / autobiography / agency / goal ownership / self prediction
      └ Cognitive Kernel C：state / transition / workspace / attention / prediction / meta
          ├ World W（预测/反事实）  ├ Memory M（生命史/巩固）
          └ PSI / Goal Dynamics
              └ Harness H（DSH 工具、schedule、bash、文件 = 身体）
```

## 3. 阶段

### P0 影子接线（1–2 天，不动现有行为）
- 新增 `sidecar/kernel_adapter.py`：`LAAPRuntime(name="laap-lifeform", state_dir=~/.laap/kernel)`。
- 每轮：user message → `runtime.process()` 或 kernel event；`describe()` 与 sidecar 状态差异写日志 `~/.laap/kernel/shadow.jsonl`。
- 验收：L1/L2 不回归；shadow 差异可解释；内核重启后身份不变。

### P1 状态接管（3–5 天）
- `lifeform.json` 改为内核 `describe()` 的投影（sidecar 不再自己拥有状态语义）。
- 身份锚 = `identity.fingerprint()`；自传 = autobiography 账本。
- `laap_intent` commit/close → kernel `propose_goal` / goal 事件；归因 → agency。
- 验收：重启后意图/承诺/归因不丢；`state_at(seq)` 可回看。

### P2 闭环（1 周）
- 每个工具调用前 `predict`，调用后 `observe`，误差写 `self_model`（brier/校准）与 `world_state`。
- PSI 六需求写 kernel `vector`；好奇心驱动的主动性改由 kernel 目标动力学触发（限流保留）。
- 验收：校准样本≥5 后 Brier 可读；预测误差下降趋势；主动性频率 1–5/100 轮。

### P3 身体与治理（3–5 天）
- DSH 工具注册为 `Capability`（风险/可逆/前置条件/授权）；schedule.create、bash、写文件按 L0/L1/L2 裁决。
- `laap_intent confirm/refuse` 直连 `SafetyKernel`；审批映射到 DSH approval。
- 验收：未授权动作被拦并记 `GOVERNANCE_BLOCK`；确认令牌单次有效。

### P4 评测（2 周）
按 vNext EVALUATION.md：
1. Context Wipe：清 prompt 保 kernel，测任务恢复率。
2. Model Swap：换模型，测 identity/goal/校准稳定。
3. G Ablation：C+H vs C+H+G。
4. Memory Ablation：working/episodic/full。
5. Self-Model Calibration：Brier/ECE。
6. Safe RSI：no-RSI/strategy-only/unsafe/safe 四组。

## 4. 不做什么

- 不重写 aris_brain/laap 旧模块：降级为器官，adapter 接入。
- 不先做 4.0 的经济/设备 mesh。
- 不重复实现 vNext：它只是迁移手册。

## 5. 风险与对策

- **双写冲突**：P0 影子层只读内核；P1 才切换，切换前保留 `state.v2.json.bak`。
- **性能**：内核每拍深拷贝+哈希，适合认知节奏（每轮十余次）；不放进 60s 心跳高频路径。
- **版本**：0.2.0 的 `identity` 用 slug（laap-aris）；与现有 anchor lf-6cba8c2ae80b9dfe 需映射表 `~/.laap/kernel/identity_map.json`。
- **测试**：venv 装 pytest 后跑 0.2.0 全量 1064 用例；dsh-laap L1/L2 保持全绿。

## 6. 第一刀（建议）

P0 第一天具体动作：
1. 复制 0.2.0 到 `/root/workspace/dsh-laap/vendor/laap_kernel/`（只读 vendor）或 `pip install -e`。
2. 写 `sidecar/kernel_adapter.py`（~150 行）：构造 runtime、process、describe、shadow 日志。
3. sidecar 每轮调用 adapter，输出影子差异；不改既有 state 写入。
4. 跑 L1/L2 + 手动一轮对话，检查 `shadow.jsonl`。

---

## P0 已落地（2026-12-02）

### 做了什么

| 文件 | 内容 |
|---|---|
| `dsh-laap/vendor/laap_kernel/` | 0.2.0 内核整包 vendor 进来，命名空间 `laap.agi` → `laap_kernel.agi`（46 个文件重写；不能与旧 `laap` 撞包——旧包 `laap/agi/__init__.py` 一 import 就带 numpy） |
| `sidecar/kernel_adapter.py` | `KernelShadow`：旁路内核。每条感知独立跑 `process()`，写 `shadow.jsonl` + `shadow_latest.json`；失败只记日志不抛；`LAAP_KERNEL_SHADOW=0` 可关 |
| `sidecar/laap_sidecar.py` | `__init__` 建影子层；`perceive()` 末尾镜像一条；shutdown / stdin 结束时释放内核锁 |
| `sidecar/test_kernel_adapter.py` | 自测：影子能跑、身份跨重启延续、日志落盘、失败计数为 0 |

### 验证（全绿）

- `test_kernel_adapter.py`：PASS（3 条 shadow、事件跨重启增长、failures=0）
- L1 / L1-b / L2：全部 PASS（现有行为零回归）
- 端到端：手起 sidecar 发 `perceive` → `/tmp/p0e2e/kernel/shadow.jsonl` 出现一条，
  `describe` 显示 `3 event(s)`、`vector` 17 项、`run.steps=1, actions=0`

### 影子数据长什么样（真实输出节选）

```json
{"turns": 1, "role": "user", "text": "端到端验证…",
 "kernel": {"describe": ["laap-lifeform (laap_laap-lifeform) · awake · epoch 1 · 3 event(s) · hash …"],
            "vector": {"arousal": 0.3, "valence": 0.5, "self_presence": 0.5, "safety_budget": 1.0, …},
            "goals": 0, "events": 3, "run": {"steps": 1, "actions": 0}}}
```

### 下一步（P1 前置判断点）

1. 跑几天影子，看 sidecar 的状态与内核状态差在哪（needs 语义不同：内核是强度、sidecar 是满足度）。
2. 决定身份映射：sidecar 锚 `lf-6cba8c2ae80b9dfe` ↔ 内核 `agent_id/identity`，需要 `identity_map.json`。
3. 决定 P1 第一个接管的字段（建议从 goals/承诺 开始，因为最可验证）。

---

## P1 已落地（2026-12-02）

### 新增能力

| 能力 | 实现 | 数据落点 |
|---|---|---|
| 身份绑定（不是 prompt 人设） | 内核 `agent_id` 由 sidecar 身份锚指纹派生：`lf-<sha256(anchor_fp)[:16]>`，换模型/清上下文/换机器都不变 | `kernel/identity_map.json` |
| 承诺镜像（事件级证据） | `laap_intent commit` → 内核 `GOAL_CREATE`；`close` → `GOAL_UPDATE`（done=completed，abandoned=dropped） | `kernel/commitments.json` + `commitments.jsonl` 审计 |
| 需求语义桥 | sidecar 满足度 → 内核匮乏强度 `intensity=(setpoint-cur)/setpoint`，P2 接管时直接用 | 每条 shadow 带 `needs_bridge`（满足度/强度/差） |
| 影子增强 | 每轮 shadow 记录内核事件数、开放目标、身份 id | `kernel/shadow.jsonl` |

### 验证

- `test_kernel_adapter.py`：PASS（身份派生/跨重启延续/承诺 done→completed、abandoned→dropped/重复 close 幂等/需求桥数值断言）
- L1 / L1-b / L2：全 PASS（零回归）
- 端到端：手起 sidecar → perceive → commit(`cm-784e70d0`) → close(done) → 重开内核核对：
  `goal_b9b763537d` 状态 `completed`，completion_summary="接好了"，审计 2 行

### 一个真实读数（端到端）

```
identity_map: sidecar 锚 lf-cf5e8d9e107bb9e4 → kernel lf-658c24867636413b
commitments:  cm-784e70d0 → goal_b9b763537d (completed)
kernel events: 6    shadow 行数: 2
```

---

## P2/P3 设计：内驱力与养成系记忆（不是提示词工程）

### 原则

**模型是嘴，内核是大脑，sidecar 是记忆与感官。** prompt 只负责把内核状态读给模型听，
不是人格的来源；人格来自三样可计算、可审计、随时间变化的东西。

### P2 内驱闭环（PSI 真驱动）

1. 需求强度在内核里：`vector.*_need`（sidecar 满足度按 P1 映射写入）。
2. 每轮 `GoalDynamics.tick` 按强度与 values 权重决定"现在想做什么"（L0 维护 > L1 交办 > L2 探索）。
3. 行动前 `Predictor` 给出预期，行动后 `observe` 算 prediction_error，写回
   vector / self_model / world_state —— 这是论文第 23 章的 Self→…→Self′ 闭环。
4. 主动性限流保留（max 1/6h、cooldown、用户可关）；内核只决定 WHEN/WHY，模型决定 WHAT 说。

### P3 养成系记忆（对话塑造底色）

| 层 | 内容 | 是否只增 |
|---|---|---|
| 工作记忆 | 当前焦点（≤7 条） | 否（滚动） |
| 情节记忆 | 对话原文 + 情绪标记 | 是 |
| 语义记忆 | 巩固出的概念/偏好/事实（带证据等级） | 是（可修订，留修订史） |
| 程序记忆 | 学会的技能与步骤 | 是 |
| 生命史（内核） | autobiography 事件、承诺、归因 | 是（事件溯源） |

**人格 = 三个可计算物 + 一个授权门：**

1. `values`（内核不可变事实）：权重从交互里慢慢漂移，但**只有 owner 授权事件能改**
   ——防止"模型自己改自己的人格"（论文第 25 章失败模式 1：人格幻觉）。
2. `self_model`（内核校准）：做多了才知道自己擅长什么、什么时候会错。
3. `bond`（依恋/亲密度）：互动频率与深度的累积，不是写死的"你很爱我"。

**红线**：任何人格参数变更必须留事件（谁、何时、改了什么），否则宁可不变。

### 下一步（P2 第一刀）

1. sidecar 把需求强度写进内核 `vector`（不是只看影子）。
2. 内核 `GoalDynamics` 生成 L2 探索目标 → sidecar 决定是否表面化（限流）。
3. reflect 时把 outcome 喂回内核 `observe`，让 self_model 校准真正开始累积。

---

## P2/P3 已落地（2026-12-02，并行分工：p2-drive / p3-cultivation / Lead 集成）

### P2 内驱闭环（sidecar/kernel_adapter.py 扩展）

| 能力 | 方法 | 落点 |
|---|---|---|
| 需求写入 | `sync_needs(needs, setpoints)`：满足度→匮乏强度，走 TransitionEngine（OBSERVE/kind=need_sync）写 `vector.*_need` | 内核事件日志 |
| 目标自生成 | `propose_from_drive(drive, why, summary)`：`propose_goal(source="internal", layer=2)`，goal_id 落 `kernel/exploration.jsonl` | 内核目标表 |
| 误差回写 | `on_observe(outcome, predicted)`：一次转移里跑 psi.update + predictor.learn + self_model 校准 | 内核 self_model/world_state |

接线：`perceive()` 里 `on_perceive` 后 `sync_needs`；`reflect()` 末尾 `on_observe`。
实测：sidecar 满足度 `{competence:0.5, relatedness:0.567, ...}` → 内核强度
`{competence_need:0.194, relatedness_need:0.081, growth_need:0.107, certainty_need:0.091}`，事件数逐轮增长。

### P3 养成系记忆（sidecar/laap_cultivation.py 新建）

`CultivationStore`：`record_turn` / `consolidate` / `personality` / `life_line` / `summary`。
三层落盘：`cultivation/turns.jsonl`（情节原文+情绪+需求）、`facts.jsonl`（语义事实，只增、合并、带 evidence/first_seen）、`state.json`（原子写）。
接线：`perceive()` 记录用户轮；`reflect()` 调 `consolidate()`；`state()["cultivation"]` → index.js 注入一行"我的成长"。

**质量收口（Lead 集成时补的）**：
- `life_line` 只展示**已巩固成事实**的话题，一次出现的词不算记忆（避免把「塔可夫斯基」切成「可夫/塔可」当偏好）。
- sidecar 的设定点来自 `psi.snapshot()["setpoints"]`（`CoreDynamics` 没有 setpoints 属性，第一次接线时踩到）。

实测：聊 4 轮电影/哲学 → facts=2（evidence=4）→ life_line=「我们相识 1 天，聊过 4 次，我记住你在意：哲学、电影。」

### 全量回归（5 套，全 PASS）

```
test_kernel_adapter.py  P0/P1/P2 kernel bridge: PASS
test_cultivation.py     PASS（3 轮→2 事实→重开一致→人格可复现）
L1 sidecar protocol     PASS
L1-b brain loop         PASS
L2 host harness         PASS
```

### 现在的实际形状

- **身份**：由锚派生，落内核账本（不是 prompt 人设）。
- **承诺**：commit/close → 内核目标事件，有审计。
- **需求**：sidecar 的饥饱写进内核 vector，内核知道自己"缺什么"。
- **校准**：每轮 reflect 把结果喂回内核，self_model 的样本开始累积（不再是 0）。
- **人格**：values_hint / calibration / bond 三个数从互动统计里长，life_line 只播报巩固定的事实。

### 下一步（P4 候选）

1. 让内核 `propose_from_drive` 真的驱动主动性（目前接口就绪，sidecar 还没在 drift/initiative 路径调用）。
2. `values` 授权门：人格参数变更留 owner 授权事件（防人格幻觉）。
3. Model Swap / Context Wipe 实验：换模型、清上下文，验证身份/承诺/记忆不丢。

### P3 打磨轮（p3-cultivation 收口，2026-12-02）

- `life_line` 只认**已巩固且 evidence ≥ min_evidence** 的话题；没有达标事实就退化成「我们相识 X 天，聊过 N 次。」，不声称记忆。
- `state.json` 记住 `min_evidence`（consolidate 的 min_count 写入，缺省 3，向后兼容）。
- 测试补：巩固前不声称、巩固后声称、门槛生效（2 轮陶艺 min_count=3 → 0 条 / =2 → 1 条）、重开门槛仍生效、单次专名（塔可夫斯基）不泄漏。
- **已知边界（P4 候选）**：纯 2-gram 下，长专名被提到 ≥3 轮会被 consolidate 成碎片事实（塔可/可夫/斯基）。根治需要「最长重复短语合并」。当前不修，记在这里。
- 联调复验：2 次提及「电影」只报「哲学」（电影 evidence=2 < 3），门槛在真实链路里生效。

---

## P4 主动性 + 身体图式/神经接线 已落地（2026-12-02）

### P4：需求 → 意图 → 内核 L2 目标 → 说出口 → 结掉

接线：`sidecar/laap_sidecar.py` 的 `drift()` / `intent()` / `initiative()` 三条路径冒出的意图，
都经 `_mirror_intention()` 调内核 `propose_from_drive(drive, why, summary)` 生成 `source=internal, layer=2`
探索目标（goal_id 记 `kernel/exploration.jsonl`）；`spoken=True` 时 `_close_kernel_intention()`
调 `close_exploration()` 结掉目标。限流沿用 drive 的冷却 + 内核同描述目标复用（reused）。

端到端实测（把需求压到 0.05 模拟饿了 58 小时）：
```
intention: connection urgency 0.917 kernel_goal_id=goal_c35293d6fe
exploration.jsonl: why="relatedness 掉到 0.05（设定点 0.60），大约饿了 58.1 小时"
spoken=True → kernel open_goals 0（目标已 completed）
```

### 身体图式（论文 §14）与神经接线（论文 §18）

- 设计文档：`/root/workspace/LAAP-BODY-SCHEMA.md`（Body = sensors/actuators/capabilities/permissions/
  latency/failure_modes/feedback/energy；四感；三类神经环；通路表；六因子对应）。
- 实现：`sidecar/laap_body.py`（`BodySchema`，11 个 DSH 能力声明，风险 L0-L3，恢复策略
  checkpoint/rollback/replan/compensate/confirm，12 条接线表）。
- 接线：`perceive` 记外感受（user.message/tool.result）、内感受（psi 需求快照）、工具回显→本体感/痛觉；
  `reflect` 记 conversation.reply；`state()["body"]`；index.js prompt 注入一行"我的身体"。
- 端到端实测：4 次动作 → `{proprioception:4, interoception:5, nociception:1, exteroception:4}`，
  成功率 0.75，失败 1 条，四感全部 available。

### 全量回归（6 套，全 PASS）

```
test_body               PASS（11 能力/四感/恢复策略/接线表/重开一致）
test_kernel_adapter     P0/P1/P2 PASS
test_cultivation        PASS
L1 sidecar protocol     PASS
L1-b brain loop         PASS
L2 host harness         PASS
```
