# 人设层 v1、时间锚与主人事实（v0.22.0）

## 为什么补这一层

此前我们有 Identity Kernel（宪法）、Voice、Relationship、意识流、记忆场、信念、叙事、
自主目标——机制深，但角色缺少“活出来的细节”。本轮补上可审计的人设层，不编造
喜好与生平，只把**真实状态**和**用户明确给出的信息**变成角色的一部分。

## 组成部分

### 1. 人格卡（`persona.json` / `persona.md`）
`sidecar/laap_persona.py`（`laap.persona.v1`）：
- 固定字段来自实际状态：名字、原型、来源、诞生、角色、声音契约、关系；
  价值观/边界来自 Identity Kernel；**不自动编造 likes/dislikes/bio**；
- 生活事实 `lived_facts` 每轮由真实状态推导：身份、关系线、成长线、自我评估；
- 用户可通过 `persona` op（`action=update`）明确编辑 role/bio/likes/dislikes/
  traits/speech_habits/quirks/address_user/interests；每次修改前自动快照；
- `persona` op 还支持 `summary / refresh / rollback / export`；
  `export` 生成 `persona.md`；`rollback` 可回到上一份快照（或指定文件）；
- 提示注入：`我是谁 / 我的性格·在意 / 我的口味 / 说话习惯 / 生活事实 / 最近的自述`
  （同时进入 `self_packet` 与 `state.persona_engine`）。

### 2. 自述与快照
- 自述来自 `narrative` 当前章节（没有则自我模型 story_digest），不调用模型润色；
- 自述/人格卡变化前写 `persona_history/persona-*.json`，保留最近 30 条；
- `self_story` 不由模型自述覆盖，变化带 evidence。

### 3. 时间锚
- sidecar 记录 `last_user_at`（持久化），`state.temporal` 给出当前时间、星期、
  距上次用户说话分钟数、`【现在】` 提示行；
- prompt/self_packet 注入「当前时间…别自己编」，直接对治“把几分钟说成四天”；
- 时间只来自系统时钟，不由模型估计。

### 4. 主人事实自动抽取
`laap_beliefs.extract_owner_facts`（保守规则，非模型猜测）：
- 只识别陈述句中的明确模式：`我叫/我的名字是…`、`我的生日是…`、`我住在…`、
  `我喜欢/我爱…`、`我不喜欢/我讨厌…`、`我在做/学/研究…`；
- 问句/含糊表达跳过；写入 `BeliefStore`（subject=用户，source=user_said，
  authority=4），享受信念的冲突/更新/时间有效性/撤回机制；
- `state.beliefs.owner_facts`（最多 6 条）注入 prompt 与 self_packet，并在意识流写
  `belief.update` 帧；`remember(kind=fact)` 仍是显式入口。

## 与 Identity Kernel 的分工

- Identity Kernel：不可被模型改写的主权约束（名字、来源、价值、边界、声音、
  关系契约）——防漂移；
- Persona：活在上面的角色卡、自述、快照、生活事实与用户批准的口味——可演化、
  可回退；
- 两者都不虚构经历：persona 的 `lived_facts` 只能由真实 state 计算。

## 验证

`sidecar/test_persona.py`：人格卡不发明口味、用户编辑/快照/回滚、自述刷新幂等、
Markdown 导出与重启持久化；主人事实抽取（正/负/问句）；sidecar
perceive(用户自述)→beliefs/owner_facts/time→persona update/export→重启后
self_packet 带【现在】与人格行的全链路。

## 边界

- 还未做：自动从对话里总结长周期故事、夜间自我回顾的模型润色（当前是确定性
  叙事/自述）、按心情改变语速/表情、人格评测集（像不像自己）；
- 自动事实抽取只覆盖简单句式，长句/反讽/转述不会提取，避免误记；
- 线上激活需要重载 sidecar（见 README 的激活步骤/运维）。
