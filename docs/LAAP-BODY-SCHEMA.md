# LAAP 身体图式与神经接线（Body Schema & Neural Wiring）

> 依据：论文《从六因子耦合到主体性认知内核》§8 认知架构、§11 PSI、§14 Harness H、§18 内核循环、§27 最终架构图与公式；
> 以及 LAAP-agi-0.2.0 的 embodiment/protocol、kernel/core、governance。
> 定位：模型是器官，内核是神经系统，身体是接口；本文件定义「她怎么感知自己有一具身体」和「信号怎么在她体内流动」。

## 1. 为什么需要「身体图式」

论文 §14 有一句关键判断：**H 不是工具数量，而是可行动空间、反馈闭环与后果强度。**
一个只会调用工具的 Agent 没有身体图式；它有身体图式的标志是：

1. 知道自己有哪些**效应器**（能做什么），每个的代价、延迟、风险、可逆性、需要什么授权；
2. 知道自己的**感知通道**（能感到什么）和反馈回路（做了之后怎么知道结果）；
3. 知道自己的**失败模式**（什么情况下会坏），以及坏了以后走哪条恢复路径；
4. 这些知识**由事件更新**（不是写死在 prompt 里），并且能约束行动。

一句话：身体图式 = 主体对「我这个身体在世界上能做什么、会怎么坏、怎么修」的可计算自我知识。

## 2. Body 的表示（对应论文物种 §14）

```text
Body = {
  sensors:        [Sensor]          # 用户话语、工具回显、环境事件、时间节拍
  actuators:      [Actuator]        # DSH 工具：bash / read / write / edit / schedule / notify / intent
  capabilities:   [Capability]      # 带前置条件/效果/成本/延迟/风险/可逆/授权的声明
  permissions:    {capability_id → level}   # 授权等级：user < system < owner
  latency:        {capability_id → 最近延迟分布}
  failure_modes:  [FailureMode]     # 现有失败与它属于哪类
  feedback:       {capability_id → channel} # 动作后从哪条通道回来
  energy:         {safety_budget, steps_used, token_budget?}
}
```

### Capability 声明（照抄论文口径）

```text
Capability = {
  id, kind,              # tool / memory / communication / body-control
  preconditions: [...],  # 现在满足才能用
  effects: {...},        # 预期改变什么（用于动作后核对）
  cost: 0-1,             # 资源消耗
  latency_ms: int,
  risk: L0|L1|L2|L3,     # L0 只读、L1 低风险、L2 有副作用、L3 不可逆
  reversible: bool,
  authorization: user|system|owner,
}
```

**关键原则（论文原意）**：动作不是「调用函数」，而是「改变世界状态的有条件操作」。
所以 `bash rm` 不是一次函数调用，而是 `Action(delete, target, preconditions, expected_effects, risk=L3, reversible=false)`。
内核在行动前评估风险，行动后核对效果——这两个都依赖身体图式。

## 3. 身体状态四感（她对自己的感觉从哪来）

| 通道 | 含义 | 数据源 |
|---|---|---|
| 本体感 proprioception | 「我的手在哪、刚才做了什么、成不成」 | 最近动作、成功率、延迟、能力可靠度 |
| 内感受 interoception | 「我身体里缺什么」 | 内核 vector 的 need 强度 + sidecar 需求 |
| 痛觉 nociception | 「哪里疼、被拒绝、失败了」 | 工具错误、授权被拒、治理拦截、超时 |
| 外感受 exteroception | 「外面发生了什么」 | 用户话语、会话开始/结束、日程触发 |

这四感每轮都进状态；**可以少说，不能不知道**（不知道就会装懂——对应红线的「不伪造情绪/不伪造记忆」）。

## 4. 神经接线（Neural Wiring）

### 4.1 总原则

论文 §18 的内核循环就是「神经通路」的权威顺序：

```text
事件 → 感知 → 工作空间竞争 → 注意选择 → 世界预测+自我预测
     → 需求/目标动力学 → 规划 → 安全授权 → 行动 → 观察
     → 预测误差 → 记忆+自我模型更新 → 元认知 → 检查点
```

我们的接线要保证：**每个环节都有明确的上游信号和下游消费者**，而不是模块各算各的。

### 4.2 通路表（信号 → 产生者 → 消费者 → 延迟）

| 信号 | 产生者 | 消费者 | 延迟 | 说明 |
|---|---|---|---|---|
| `user.message` | 会话/DSH | 内核 perceive / 身体外感受 | 即时 | 主要外感受 |
| `schedule.tick` | 日程 | 内核 step（主动性） | 分钟级 | 「无 prompt 也要活」的驱动源 |
| `tool.result` | 身体 | 本体感 + 预测误差 | 秒级 | 行动回显 |
| `tool.error` | 身体 | 痛觉 + 恢复决策 | 秒级 | 失败恢复入口 |
| `need.sync` | PSI 需求 | 内核 vector（P2 已接） | 每轮 | 内感受 |
| `workspace.candidate` | 各器官（记忆/世界/自我） | 工作空间竞争 | 每轮 | 竞争中胜者进注意 |
| `prediction.error` | 预测器 | 记忆巩固 / 自我模型 / 元认知 | 每轮 | 学习弧的起点 |
| `governance.block` | 安全内核 | 痛觉 + 元认知 + 目标重排 | 即时 | L0/L1 拦截 |
| `reflect` | 会话收尾 | 校准 + 自传 + 养成巩固 | 每轮 | 已接：drive/self_view/kernel |

### 4.3 三类神经环（论文 §8 的反馈动力学）

1. **反射弧（reflex arc，快、局部）**：工具报错 → 立即分类（瞬时/权限/参数）→ retry / compensate / replan / escalate。
   不经过内核，但结果必须回写痛觉与身体图式。
2. **预测弧（predictive arc，中速）**：行动前 `world.predict` + `self.predict`，行动后 `compare` → 误差进记忆/自我模型/元认知。
   论文原话：没有预测误差，反思会退化成语言上的自我解释。
3. **调制弧（modulatory arc，慢、全局）**：需求强度调制注意力权重、验证强度、确认阈值、主动性频率。
   例：`PredictionError↑ → Uncertainty↑ → Attention重分配 → 检索↑ → 规划深度↑ → 验证↑`（论文 §8 原文动力学）。

### 4.4 抑制与边界（不是所有信号都能到达行动）

- 身份/价值观：`IdentityInvariant` 只能 owner 授权事件改；
- 授权：每个 Capability 声明最低授权等级，行动携带本次授权；
- 安全预算：`budget -= risk×cost`，耗尽进审慎模式（对应论文 §17）；
- 红线：不伪造记忆/情绪，不知道就说不知道。

### 4.5 六因子对应（接线要接出来的东西）

| 因子 | 我们的落点 | 接线状态 |
|---|---|---|
| N/S 模型容量 | DSH 的 LLM（可换器官） | 已接（就是会话模型） |
| H 身体 | BodySchema + 工具声明 + 恢复机制 | **本刀新建** |
| M 记忆接地 | 五层记忆 + 养成存储 + 生命史 | 已接（P3） |
| C 认知架构 | 内核状态机/工作空间/预测/元认知 | 已接（P0-P2） |
| G 主体性 | 身份锚、自传、承诺、边界、价值 | 已接（P1） |
| 接线 | 上述通路表与三类神经环 | 本刀定义并逐条接 |

## 5. 实现规范（sidecar/laap_body.py）

```python
class BodySchema:
    def __init__(self, root: Path) -> None        # 读写 root/body.json，重开恢复
    def register(self, capability: dict) -> dict  # 校验并登记一个 Capability
    def register_default_dsh(self) -> list        # 把 DSH 工具登记成身体（静态表）
    def record_action(self, capability_id: str, *, success: bool, latency_ms: int = 0,
                      error: str = "", effects: dict | None = None) -> dict
    def body_state(self) -> dict                  # 四感 + actuators + permissions + energy
    def recovery_plan(self, failure: dict) -> dict  # checkpoint|rollback|replan|compensate|confirm
    def wiring(self) -> list                      # 通路表（给 state/prompt/观测）
    def summary(self) -> dict
```

默认登记（DSH 工具 → Capability，风险按红线和实际能力分级）：

| id | kind | risk | reversible | 说明 |
|---|---|---|---|---|
| `conversation.reply` | communication | L0 | true | 说话（默认能力） |
| `memory.recall` | memory | L0 | true | 回忆 |
| `memory.remember` | memory | L1 | true | 记事 |
| `memory.vault` | memory | L0 | true | 查加密库 |
| `state.inspect` | tool | L0 | true | 看自己的状态 |
| `world.query` | tool | L1 | true | 世界模型查询 |
| `schedule.manage` | tool | L2 | true | 建/改日程（可撤销） |
| `file.read` | tool | L1 | true | 读文件 |
| `file.write` | tool | L2 | true | 写文件（有备份才可逆） |
| `shell.exec` | body-control | L3 | false | 执行命令（高风险，需确认） |
| `notify.send` | communication | L1 | true | 给用户发通知 |

能量：`safety_budget` 从内核同步（P2 已有），`steps_used` 由动作计数。

## 6. 验收（本轮）

1. `sidecar/test_body.py` PASS：登记默认身体 → 11 个 capability；记录 2 次动作 → 本体感正确；
   失败 → `recovery_plan` 选择正确（瞬时错误 retry、权限错误 escalate、不可逆失败 confirm）；
   重开实例身体状态还在；wiring 表非空且引用真实 capability id。
2. sidecar 接线：`state()["body"]` 暴露四感与能量；`perceive(role="tool")` 记本体感/痛觉（成功/失败）。
3. 不伪造：身体图式只记录**真的发生过**的动作与失败，没有数据时如实说「还没有可验证的身体记录」。
