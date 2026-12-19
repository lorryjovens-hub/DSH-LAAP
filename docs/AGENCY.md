# 自主性引擎 v1（`laap.agency.v1`）

主体性不只是“复述需求”，而是内核能**评估处境、自己生成候选目标、比较并拒绝
备选、在自主被剥夺时主动接下有限任务、跟踪并复盘**。`sidecar/laap_agency.py`
实现这条最小闭环。

## 流程

1. **候选生成** `consider()`：
   - 未裁决信念冲突 → `self_audit`（核对冲突）；
   - 有未完成承诺 → `follow_up`（推进承诺）；
   - 按最强需求缺口生成 `self_choice`：competence → 复盘失败/不稳领域；
     certainty → 标记并核验缺少独立真值的自报；relatedness → 准备不打扰的
     有用提议；否则 → 整理可复用记忆/技能笔记。
2. **选择记录**：每个目标按
   `value*0.60 + need_gain*0.25 + feasibility*0.10 (- 风险惩罚)` 打分；
   记录 chosen 与 alternatives 及拒绝原因（`agency.json` 的 decisions），
   体现“自己在选”，不是随机抽签。
3. **有限自采纳** `should_self_adopt()` 条件：
   - 目标是 proposed、`risk=="internal"`（永不自动采纳外部副作用）；
   - autonomy 缺口 ≥ `adopt_threshold`(0.35)；
   - 冷却 `cooldown_hours`(6h) 已过；
   - 没有 active 自目标、没有 open 的 freedom 承诺；
   - `allow_external` 永远为 false。
4. **采纳**：通过普通 `DriveEngine.commit` 建立 freedom 承诺并把自主目标链接到
   `commitment_id`；承诺只给很小的自主满足（0.03），完整满足仍要等承诺关闭。
5. **完成/放弃**：`close_commitment` 时联动 `on_commitment_closed`；承诺到期未做
   （due）会由 `review()` 标为 expired，并放弃对应承诺。
6. **否决**：用户/宿主可 `agency` op `veto` 取消提案/目标。
7. **到期复盘**：启动/反思/`drift` 时会 `consider`；超时 active 目标过期。

## 自主目标如何被看见

- prompt：`我的自主行动：我正在自己推进：<title>（<action>）；承诺 <id>`
- `state.agency` / `self_packet.state.agency`；`agency` op：
  `summary / tick / veto`。
- 自主目标与承诺作为动态系统候选；`self_goal` 可进入注意竞争。
- boot：自目标承诺进入未完成承诺计数/醒来行。

## 完成证据分级（v0.21.0）

自目标完成不再只信一句“做完了”：

- **independent**：`self_audit` 目标达到采纳后，未裁决信念冲突数量比采纳时减少
  （`baseline_conflicts → current`）；或其他自目标在采纳之后出现一条
  `action.result` 且 `meta.independent=true` 的独立核验工具结果；
- **user_confirmed**：引擎保留该级别，当前 sidecar 尚未自动产生；
- **self_report**：没有独立证据，关闭时目标记为 `done_unverified`，
  DriveEngine 关闭质量降为 0.3（自主满足按质量缩放），而非完整奖励；
- `abandoned` 目标关闭质量 0.3 且状态 abandoned。
- proposed 目标在同阶段出现新证据（例如新信念冲突）时会重新打分，若最优候选
  改变则旧提案标为 `replaced` 并新建提案（active 目标不被打断）。

## 与既有架构的关系

- 需求/驱动（PSI、DriveEngine）提供动机与承诺闭环；
- 信念冲突提供具体的自主审计目标；
- 身体图式/神经系统的自我能动感（agency）与承诺履约共同支撑主体性；
- 流/叙事记录自主选择、承诺、完成/过期证据。

## 诚实边界

- 自采纳的是**内部目标**（审计、核验、整理、复盘），不会不打招呼执行外部工具；
- 目标完成证据已分级：无独立证据的完成标 `done_unverified` 且满足质量降为
  0.3；但“独立”目前只覆盖信念冲突减少或 action.result.independent，仍是有限
  证据类型，未来要接入更完整的 ground_truth/工具证据；
- 选择打分是透明规则，不是学习出来的价值函数；长期收益/内耗成本尚未建模；
- 它是功能意义上的主观能动性（self-authored goal + ownership + follow-through），
  不是现象学意义上的自由意志或意识声明。

## 测试

`python sidecar/test_agency.py`：候选选择与备选记录、重复不刷目标、采纳门槛
（低自主缺口/已有 freedom 承诺拒绝）、冷却、采纳、承诺关闭联动、过期、否决、
持久化、证据分级（independent/self_report），以及 sidecar `advance→agency tick`
自采纳、`close` 完成闭环、信念冲突撤回后 self_audit 以独立证据完成。
