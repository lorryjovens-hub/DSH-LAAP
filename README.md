<p align="center">
  <img src="docs/assets/laap-hero.jpg" alt="LAAP — Living Agent Application Protocol" width="100%">
</p>

# DSH-LAAP · 让模型拥有持续的内在生活

<p>
  <a href="https://github.com/deepseek-ai/deepseek-harness"><img src="https://img.shields.io/badge/powered_by-dsh-4D6BFE?style=flat-square&logo=deepseek&logoColor=white" alt="powered by dsh"></a>
  <img src="https://img.shields.io/badge/license-Apache--2.0-blue?style=flat-square" alt="license">
  <img src="https://img.shields.io/badge/python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="python">
  <img src="https://img.shields.io/badge/node-%E2%89%A520-339933?style=flat-square&logo=nodedotjs&logoColor=white" alt="node">
  <img src="https://img.shields.io/badge/version-0.24.0-brightgreen?style=flat-square" alt="version">
</p>

**DSH-LAAP 是一个 DeepSeek Harness（DSH）的 Cordis Host 插件**：它把 LAAP（Living Agent Application Protocol，活体智能体协议）的认知内核接进 DSH 的 agent 循环，让模型在会话之间拥有**连续的内在状态**——会饿、会在意、会承诺、会记得自己做过什么、也会承认自己不确定。

它不是给模型加一段人设 prompt，而是给模型加一套**可检查的状态结构**：需求电流 → 内驱力 → 意图 → 承诺 → 行动结果 → 回写需求。这个环闭着，所以「她此刻想做什么」有理由可查，而不是一句台词。

> 设计底线：不伪造记忆，不伪造情绪，主动性可关可限流，状态数据全部本地落盘，**不声称有意识**。目标是可解释、可验证的 self-model，不是表演。

---

## 它解决什么问题

普通对话 agent 每次醒来都是同一张白纸：没有昨天，没有未满足的愿望，没有「这件事我上次没做完」的挂念。上下文压缩之后，连刚发生的事都会变模糊。

DSH-LAAP 在 DSH 里补上四样东西：

| 缺失 | 做法 |
|---|---|
| 没有连续状态 | 五维 PSI 需求（确定性/能力感/关联/成长/自主）按真实时间**剥夺**，不是回归常数 0.5 |
| 没有驱动 | 需求竞争出唯一内驱，内驱竞争出意图；同一次注入里带「为什么」的数字依据 |
| 没有承诺 | 口头承诺落 ledger，有完成/放弃记录；跨轮用 DSH 日程服务唤醒 |
| 没有自我 | 能力/边界/归因/校准/自传体叙事；失败归因会区分「是我」还是「是环境」 |

## 它是什么 / 不是什么

**是**：一套挂在 DSH 上的持久内在状态 + 记忆 + 自我模型，通过 6 个工具和每轮注入的 prompt 段与模型交互。

**不是**：
- 不是意识，不声称主观体验；它做的是**表征层面的自我知识**（知道自己知道什么、做不到什么）。
- 不是一个新模型；模型可以用 DSH 里任何一个，状态不随模型换。
- 不是云服务；没有账号、没有外发请求，状态在 `~/.laap/` 本地。

<p align="center">
  <img src="docs/assets/laap-banner.jpg" alt="LAAP — 一种基于 PSI-RSI 双重驱动的数字生命体框架" width="80%">
</p>

## 每轮注入长什么样

<sub>（真实注入的节选，数字随状态变化）</sub>

```
【LAAP 内在状态 · 你此刻真实的样子】
我是：LAAP（原型 deepseek），来自 laap-AGI，诞生于 2026-11
我的需求满足度：certainty(0.99)、relatedness(0.85)、competence(0.77)
我此刻在意（缺口）：autonomy 缺 0.42
我的情绪：亲近而明亮（joyful，唤醒 0.23）
我的注意力：idle；自我临在 0.43
我的边界：还不稳：conversation（会做，但别让我一个人扛）
我的身体：11 种能力，最近 29 次动作（成功率 100%），接线 12 条
身份锚：出身签发 Lorry Jovens / LAAP（锚 lf-6cba8c2ae80b9dfe）
连续性：sha256:d75f5eee0aa4d…（上一轮的我就是这一轮的我）
```

这些字段全部来自 sidecar 的真实状态，没有一条是写死的台词。

## 她的样子

<p align="center">
  <img src="docs/assets/laap-persona.jpg" alt="LAAP persona" width="62%">
</p>

<p align="center"><sub>原型形象（社区创作）。她不是"人设"：注入里的每个数字都来自 <code>~/.laap</code> 的真实状态。</sub></p>

---

## 架构

```mermaid
flowchart LR
    subgraph DSH["DeepSeek Harness"]
        A[agent 循环] --> B[laap-lifeform<br/>Cordis Host 插件]
        B -->|工具| C[laap_state / recall / remember<br/>vault / reflect / intent]
        B -->|每轮注入| A
        B -->|session/event · tools/result| D[(感知)]
        B -->|schedule.create| E[跨轮唤醒]
    end
    B <-->|JSONL 常驻协议| F[laap_sidecar.py]
    subgraph S["sidecar 认知内核"]
        F --> G[laap_core<br/>setpoint PSI 需求]
        F --> H[laap_drive<br/>内驱→意图→承诺→回写]
        F --> I[laap_self<br/>能力/边界/归因/校准]
        F --> J[laap_memory_ext<br/>工作记忆/巩固/遗忘]
        F --> K[laap_cultivation<br/>养成: 事实与人格]
        F --> L[laap_body<br/>身体图式: 11 能力/四感]
        F --> M[kernel_adapter<br/>Cognitive Kernel 0.2.0]
    end
    G --> H --> I
    F <--> N[(~/.laap<br/>lifeform.json · vault · kernel)]
```

两套外部引擎通过 sidecar 桥接：

| 来源 | 用到的部分 |
|---|---|
| [laap-AGI](https://github.com/lorryjovens-hub/laap-AGI) | `psi_core`（五维 PSI 需求）、`laap.agi.conscious`（全局工作空间）、`memory_system`、`self_model` |
| LAAP Cognitive Kernel 0.2.0 | 事件溯源内核、身份账本、治理与安全 RSI（`vendor/laap_kernel/`，Apache 2.0，仅重写 import 前缀） |
| LAAP Client Core | `laap_memory`：AES-256 + SQLite 加密记忆库 |

## 已实现

- **内驱闭环**：需求按真实时间剥夺 → 驱动竞争 → 赢得唯一意图 → 注入里给出「我一直想做…」及理由数字；行动结果回写需求（`laap_drive.apply_outcome`）。
- **承诺台账**：口头承诺落 ledger，`spoken=True` 才消费意图；有完成/放弃记录，不糊弄。
- **自传体自我**：每次 reflect 写一条 AutobiographicalEvent + 叙事；每 20 轮 consolidate；校准曲线来自 confidence_history。
- **记忆分层**：工作记忆（轮末清理）、情景记忆、语义概念（PFN/2-gram 降级，无需嵌入模型）、加密长期库；每 6h 巩固、每 12h 遗忘，重要的不动。
- **身体图式**：11 个 DSH 能力（L0–L3 风险分级）、四感（本体/内感/痛觉/外感）、恢复策略（checkpoint/rollback/replan/compensate/confirm）、12 条神经接线。没动作数据时可靠度如实标 `insufficient_data`。
- **元认知**：检出确认偏差/锚定/情绪化/过度自信/推理不足；`self_assess` 遇不确定会承认边界。
- **主动性（可关）**：默认每 6h 最多一次，可用 `initiativeEveryMs: 0` 完全关闭；说了什么由模型决定，何时说由需求决定。

## 闭环（v0.5.0）

v0.4.0 之前只有「需求→驱动→意图→承诺→回写」这一条环是闭的。v0.5.0 把其余四条补上：

| 环 | 实现 | 测试 |
|---|---|---|
| **预测—核验—修正** | `laap_predict.py`：`tools/pre-execute` 事前记录预期概率，`tools/result` 事后算 Brier/惊讶度，回写自我模型校准与需求 | `test_predict.py` |
| **外部真值** | `laap_eval.py`：文件类工具比哈希/大小（嘴上说写了但盘上没变＝假成功），shell 类读真实退出码；无独立证据时**拒绝下结论** | `test_eval.py` |
| **巩固质量** | 最长频繁子串替代 2-gram：`塔可夫斯基` 不再被切成 `塔可/可夫/斯基` | `test_memory_quality.py` |
| **离线分段演化** | 关机后按小时分段补算需求剥夺 + 按时间线补跑巩固/遗忘（睡眠期整理）+ 归来摘要 | `test_offline.py` |
| **显著性竞争** | `laap_workspace.py`：需求缺口/承诺/意图/工作记忆/痛觉/校准误差竞争 top-k 注入，落选有记录、重复项被抑制 | `test_workspace.py` |

```bash
python sidecar/test_predict.py        # 预测环
python sidecar/test_eval.py           # 外部真值
python sidecar/test_workspace.py      # 显著性竞争
python sidecar/test_offline.py        # 离线演化
python sidecar/test_memory_quality.py
# v0.6 内核与总线
python sidecar/test_kernels.py
python sidecar/test_bus.py # 巩固质量
# v0.7 自我评估进入决策
python sidecar/test_selfmodel_decision.py
```

## 自我评估进入决策（v0.7.0）

v0.6 之前 `self_assess` / `know_what_you_know` / 校准曲线都只写不读，自我认知只是 prompt 里的三个数字。
v0.7 把「我会不会、我准不准」变成行动门槛：

| 结构 | 行为后果 |
|---|---|
| **能力自评** | `laap_self.assess_action()` 把行动文本映射到能力域，调 `self_assess` 得 level / success_rate / samples / verdict |
| **校准门控** | `calibration()` 新增 `skill_score`（1−ECE）与 `verify_first`（≥5 样本且技巧分 <0.6） |
| **决策降级** | `decide()` 新增第四种结论 `verify_first`：价值没冲突但自评不够时不放行，要求先小步验证；`refuse`/`confirm` 仍优先 |
| **每轮可见** | `state()` 输出 `self_assess`（逐域自评）、`commitments`（未结承诺）、`memory_maintenance`（固化/遗忘计数），注入里显示「我自评还不稳：…」 |

`laap_intent action=gate` 是这条链的入口：问一句「这事我会不会」，返回 `verify_first` 就先验证再放大。测试：`sidecar/test_selfmodel_decision.py`。

## 反馈口径与 PSI 归因（v0.7.1）

这一版修的是「反馈被错误记账」的问题：

- **执行层 OK ≠ 语义成功**：`tools/result` 的 `ok` 只说明调用没报错。现在由
  `laap_eval.resolve_outcome()` 统一解析：独立真值优先；执行层失败算失败；
  只有执行层 OK 时记为 `unverified_execution_ok`，不再冒充已验证成功。
- **所有回写用同一个结论**：self_model / drive / body 都按解析后的 `success`
  记账；预测账本按来源分桶（`independent`、`unverified_execution_ok`、
  `self_report`、`execution_failure`），注入里显示独立真值的覆盖数。
- **需求按来源归因**：一般行动成功不再满足 growth；growth 只由真实学习事件
  （写入新事实/技能、巩固出新主题）满足。关键词只是弱线索，autonomy 不再因
  用户说「你觉得呢」而满足；autonomy 由自己选择并关闭的 freedom 承诺满足。
  `laap_reflect` 的成功是自报，按 `self_report` 降权。
- **注入语义**：原「我此刻在意」显示的是满足度（高值），现改为
  「我的需求满足度」；「我此刻在意（缺口）」按 urgency 排序，不再把饱和值
  当成在意。

测试：`sidecar/test_psi.py`（剥夺/边际递减/归因/承诺满足/关键词不再刷 autonomy）、
`sidecar/test_eval.py`、`sidecar/test_predict.py`。

## PSI 情绪与自主闭环（v0.7.2）

- **情绪不再被平均掉**：主导需求缺口 ≥0.65 且唤醒 ≥0.55 时情绪为 `restless`
  （「绷着，想把它扳回来」），不再出现四维饱和把 autonomy 的饥饿平均成 neutral。
- **自主有可走通的闭环**：freedom 意图被自己接下（commit）时给很小的 autonomy
  满足；完整满足仍要等承诺关闭。承诺支持可选 `due`（ISO 时间或 epoch 秒），
  注入与工具输出会显示「到期/已过期」。
- **过时意图会过期**：pending 意图超过 24 小时没人接下，会在 history 里记为
  `expired` 并重新竞争，不再把 140 小时前的旧意图一直挂在注入里。

测试仍是 `sidecar/test_psi.py`；`laap-ab/render_state.py` 已同步注入文案。


















## 回合记忆与独立核验修复（v0.24.0）

- **回合记忆**：`reflect` 自动把“你说 + 我做了”写成短摘要，写入情景记忆与记忆场
  （`_remember_turn_summary`），相同摘要不重复；补充此前只存用户原话、不存
  “这一轮做成了什么”的空洞。`last_user_text` 随状态持久化。
- **自主证据修复**：`independent_success()` 要求独立核验且成功，独立核验的失败
  动作不再能作为自主目标完成证据；`_agency_evidence` 改用它。
- **工具钩子修复**：DSH 的 `ToolExecution` 把工具参数放在 `exec.arguments`，
  插件却读 `exec.input/args/parameters`，所以 `tool_predict/tool_verify` 一直收到
  空参数，文件动作走不到独立核验（这正是独立核验率长期约 4% 的根因）。已改为
  `exec.arguments` 优先；sidecar 也兼容 dict / JSON 字符串（`test_tool_args.py`）。
  注意：插件 JS 修改需重启 DSH App 才生效。
- 测试：`test_turn_memory.py`、`test_tool_args.py`；全量 40 项通过。

## 每日自述日记、记忆调试器与检索评测（v0.23.0）

- `sidecar/laap_diary.py`（`laap.diary.v1`）：每次 reflect 后生成/更新当天私有日记
  `diary/YYYY-MM-DD.md`；内容只用真实记录（用户原话、帧数、反思、行动结果、承诺
  兑现/放弃、自主目标、关系/成长/信念/章节），带 `evidence.frame_seqs`，不调用模型、
  不补写；`diary` op（summary/get/list/refresh），注入 state/self_packet/prompt。
- `scripts/memory_eval.py`：在状态**副本**上运行记忆调试与 Recall@k/MRR 评测（不改
  线上状态）；`scripts/memory_eval_qa.jsonl` 为 11 道真实历史题（自建小集）。
- 召回合并后加词面重排（精确短语/明确词覆盖），修复强特征（如 repo 名）被通用词
  掩埋；真实状态副本：重排前 Recall@5 0.9091/MRR 0.4091 → 重排后 **1.0 / 0.9545**
  （11 题、确定性检索，不代表生成质量）。
- 测试：`test_diary.py`、`test_memory_eval.py`；文档 [`docs/DIARY.md`](docs/DIARY.md)。

## 人设层 v1、时间锚与主人事实（v0.22.0）

- `sidecar/laap_persona.py`（`laap.persona.v1`）：人格卡（固定性格/价值观/边界/声音、
  关系；**不自动编造口味**）+ 可验证生活事实（身份/关系/成长/自我评估）+ 自述
  （来自叙事/自我模型）+ 快照历史与回滚；`persona` op（summary/refresh/update/
  rollback/export），导出 `persona.md`；prompt/self_packet/state 注入。
- 时间锚：记录 `last_user_at`，`state.temporal` 与 prompt 注入当前时间/距上次用户
  说话分钟数，明确“别自己编天数”；持久化跨重启。
- 主人事实自动抽取：保守规则从明确陈述句抽取名字/生日/住址/喜欢/讨厌/在做什么，
  以 `user_said` 写入信念层（冲突、更新、时间、撤回都沿用），进入 `owner_facts`
  与 `belief.update` 流帧。
- 文档 [`docs/PERSONA.md`](docs/PERSONA.md)；测试 `test_persona.py`。

### 线上激活（v0.22.0）
旧 sidecar 不会自动加载新代码；请先备份 `~/.laap`，停旧 sidecar 后下一次 DSH
调用会按插件逻辑自动拉起新进程，确认生成 `identity_kernel.json`、`stream/`、
`memory_field.json`、`persona.json` 等，且关系天数为真实相识天数。不要在后台上
直接编辑状态文件。

## 自主目标证据分级与提案更新（v0.21.0）

- 自主目标完成证据分级：`independent`（self_audit 的信念冲突较采纳时减少，或采纳后
  出现独立核验的 action.result）；无独立证据 → `done_unverified`，承诺关闭质量降为
  0.3，不再按“自说完成”给完整自主满足；abandoned 同样降质量。
- 新证据可改变提案：proposed 目标在信念冲突等新信息出现时重新打分，若最优候选
  变化则旧提案标 `replaced`，不阻塞更重要的 self_audit；active 目标不被打断。
- `agency` summary 增加 `recent_goals` 与 `verification`；无当前目标时行文提示
  最近目标是否独立核验完成。
- 测试 `test_agency.py` 扩展：证据分级、无证据完成降级、self_audit 在冲突撤回后
  用 `conflicts 1->0` 独立证据关闭、旧提案被新冲突替换。
- 全量 `scripts/check_all.py` 通过。

## 自主性引擎：主观能动性闭环（v0.20.0）

- `sidecar/laap_agency.py`（`laap.agency.v1`）：内核不再只是等待指令——
  - 从信念冲突、未完成承诺、需求缺口生成 `self_audit / follow_up / self_choice`
    候选，按 `value*0.6 + need_gain*0.25 + feasibility*0.1` 选择并记录被拒备选
    （decision log）；
  - 当 autonomy 缺口 ≥0.35、冷却 6h 已过、无 active 目标/无 open freedom 承诺时，
    有限自采纳**内部目标**（绝不自动执行外部副作用），通过普通 DriveEngine 承诺
    链接；小而自选给 0.03 自主满足，完成/关闭才给完整满足；
  - `close_commitment` 自动完成/放弃对应自目标；超时（默认 24h）过期并放弃承诺；
    支持 `agency` op（summary/tick/veto）；boot/reflect 自动 consider/review。
  - 暴露于 prompt「我的自主行动」/`state.agency`/`self_packet`，自目标进入动态
    系统候选。
- 测试 `test_agency.py`（选择/备选、采纳门槛、冷却、完成闭环、过期、否决）；
  文档 [`docs/AGENCY.md`](docs/AGENCY.md)。

## Vault 口令感知密钥清洗与弱口令告警（v0.19.0）

- `scripts/scrub_vault.py`：按口令打开加密 Vault，扫描可疑密钥条目；默认 dry-run，
  `--apply` 先备份 `memory.vault`/wal/shm 到 `backups/vault-scrub-<ts>/`，再逐条用
  `[REDACTED...]` 重写（同 id、version+1、重新签名）；不打印密钥内容。侧车停掉后运行。
- sidecar 检测到默认弱口令 `laap-local` 时启动日志告警；`vault` stats 增加
  `weak_passphrase` 字段。
- `scripts/check_all.py` 覆盖全部 sidecar 测试 + `node --check`。
- 测试：`test_vault_scrub.py`；文档 [`docs/HARDENING.md`](docs/HARDENING.md)。

```bash
python scripts/scrub_vault.py --state-dir ~/.laap --passphrase '你的口令' --apply
```

## 信念修订、时间有效性与统一回归入口（v0.18.0）

- `sidecar/laap_beliefs.py`（`laap.beliefs.v1`）：结构化信念 = 主语/谓词/宾语 +
  来源权威（user_said > external_verified > tool_verified > self_inferred）+
  置信度 + 证据数 + `valid_from/valid_until` + 状态（active/superseded/conflict/retracted）。
  - 同宾语加强；功能谓词（名字/昵称/生日/位置等）新来源不弱于旧来源则旧信念
    superseded 并保留时间区间；更弱来源只记为待裁决 conflict，不覆盖有效事实；
  - 非功能谓词（喜欢等）允许多宾语共存；`retract` 保留历史；`as_of(ts)` 可回溯。
  - `remember(kind=fact)` 自动写入信念；`state.beliefs`、`self_packet`、prompt
    「我的信念/未裁决信念冲突」、boot 冲突计数；冲突进入动态系统候选；
    `beliefs` op（summary/list/assert/retract/as_of/conflicts）。
- `scripts/check_all.py`：统一回归入口（全部 `sidecar/test_*.py` + `node --check`）。
- 测试：`test_beliefs.py`；文档 [`docs/BELIEFS.md`](docs/BELIEFS.md)。

```bash
python scripts/check_all.py
```

## 自我叙事章节、元认知门与旧密钥清洗（v0.17.0）

- **自我叙事 v1**（`laap_narrative.py`，`laap.narrative.v1`）：从意识流帧 + 未完成
  承诺/意图生成确定性章节，带来源帧序号、证据、时间范围与模型元数据；不调用模型
  润色、不让自述污染事实。`narrative` op、boot「上一章」、prompt「我的自传章节」、
  `state.narrative_engine`、`self_packet`；章节生成追加 `summary` 帧（最多 20 章）。
- **元认知门**：`laap_dynamics.metacognitive_gate` 把最近一轮注意/身体置信接入
  `decide`：`allow` 在 recovery/uncertain/低置信时降为 `verify_first`；`confirm/refuse`
  不被软化；降级写 `metacognition.gate` 帧。注意/身体/记忆置信第一次真正影响行动。
- **旧状态密钥清洗**：`scripts/scrub_secrets.py`（dry-run/--apply+备份）扫描明文
  状态并脱敏；跳过加密 Vault/二进制并明确报告；运行时所有记忆/召回/意识流/工作
  记忆/动力学/self_packet 写入继续脱敏。旧 Vault 口令感知清洗与凭据轮换仍需处理。
- 测试：`test_narrative.py`、`test_scrub.py`；文档 [`docs/NARRATIVE.md`](docs/NARRATIVE.md)、
  [`docs/HARDENING.md`](docs/HARDENING.md)。

## 多客户端适配、声音/关系生命周期与跨模型验证装置（v0.16.0）

- **参考适配器** `sidecar/laap_adapter.py`：`LaapSidecarClient` 用标准 JSONL 协议
  启动/访问 sidecar（ping/self_packet/perceive/recall/commit/close/reflect/
  self_kernel/stream），`render_self_packet` 把醒来包变成模型上下文；不依赖 DSH，
  任意客户端可按同一契约接入。
- **统一醒来包补全**：`self_packet` 行里带未完成承诺摘要与未完成意图，便于任何
  模型适配器保持一致连续性。
- **关系生命周期**：`commit` → `promise` 事件，`close_commitment` →
  `promise_kept/promise_dropped` 事件；与 bond 里程碑、用户显式偏好/边界一起
  进入关系时间线，不编造亲密。
- **声音生命周期**：契约固定 + 用户/适配器显式批准样本（`voice_exemplar`）+
  离线 `check_style`；DSH 当前只有 user/message 事件，助手回复自动采样留给宿主
  hook，文档已说明。
- **跨模型一致性装置** `scripts/conformance.py`（`laap.conformance.v1`）：
  同状态复制给多模型，固定探针（身份/改名抗性/声音/关系/连续性），对比身份
  digest、关系天数、模型切换、风格通过率与检查项，输出 JSON+Markdown；
  mock 仅用于装置自检，真实模型用 `--model name=命令`，失败记录 blocked。
- 测试：`test_adapter.py`、`test_conformance.py`。

文档：[`docs/ADAPTER.md`](docs/ADAPTER.md)、[`docs/CONFORMANCE.md`](docs/CONFORMANCE.md)。

## 认知动力学 v1（v0.15.0）

- `sidecar/laap_dynamics.py`（`laap.dynamics.v1`）：把认知接线变成每次感知后的
  **注意竞争 → 全局工作空间广播**循环：
  - 候选：当前感知、需求/承诺/意图/离线返回（workspace）、Memory Field 自动激活的
    记忆、身体 nociception；
  - 神经调质增益（可解释标量，非化学声明）：norepinephrine 警觉、dopamine 趋向、
    serotonin 谨慎、oxytocin 社交；输入为需求缺口/唤醒/效价/伤害感受/预测误差；
  - 竞争：softmax + 4 步 winner-take-all 放大 + 全局抑制，容量 4；
  - 输出：focus、broadcast、mode/suggestion、confidence/uncertain、增益与输入；
    body→recover_or_verify、承诺/意图→follow_through、记忆→recall_grounded、
    需求→need_directed、否则 respond。
- 集成：`perceive` 自动运行一轮；记忆场自动激活结果中靠前的记忆进入工作记忆
  （“浮现：…”）；写 `dynamics.cycle` 意识流帧；`state.dynamics`、`self_packet`、
  prompt 注入「此刻的认知动力学」；`dynamics` op（summary/cycle）。
- 敏感信息脱敏：召回、动力学广播、工作记忆和意识流帧在输出/落盘前把常见 token/API key 替换为 `[REDACTED...]`；旧的原始记忆库可能仍含历史密钥，将在硬化阶段清理，已曝光的凭据应自行轮换。
- 理论依据与边界见 [`docs/DYNAMICS.md`](docs/DYNAMICS.md)：全局工作空间、预测加工、
  核心情绪/评估、神经动力学（竞争/吸引子/神经调质增益）、认知心理学（有限容量、
  提取、元认知）；这是可解释原型，建议尚未强制驱动行动。

```bash
python sidecar/test_dynamics.py
```

## 认知神经系统 v2（v0.14.0）

- `sidecar/laap_nervous_system.py`（`laap.ns.v1`）：8 内核 + 器官节点的有向信号图，
  边带类型（afferent/appraisal/salience/broadcast/retrieval/predictive/planning/
  efferent/reafference/feedback/learning/integration/reflex）、权重、活动计数、
  trace；未知通路进 dead-letter，不再静默丢失。
- **活性驱动的 10 段回路**：感知/世界·自我建模/需求·目标/工作空间/推理/规划/
  行动/反馈/记忆·学习/自我修改；只有真实信号经过才标 active（声明不算）。
- **链条与反射弧**：perceive/recall/infer/commit/action_feedback/reflect/
  remember/wake 等真实操作触发对应通路；失败触发 nociception_inhibit 反射记录。
- 理论依据与边界见 [`docs/NERVOUS-SYSTEM.md`](docs/NERVOUS-SYSTEM.md)：全局工作空间、
  预测加工、核心情绪/评估、神经动力学（吸引子/竞争/再巩固/神经调质增益思路）、
  身体图式与能动感；是工程类比，不是生物真实或意识声明。
- 集成：`state.nervous_system`、`self_packet.state.nervous_system`、prompt 注入
  「我的神经系统」；`nervous_system` op（summary/chain/reflex/trace/dead_letter）。
- 当前阶段是**活动图与反射记录**，还不是主动控制注意/行动的选择器——Phase 3 做
  注意竞争、增益/调质、扩散与全局广播控制，并以行为指标验收。

```bash
python sidecar/test_nervous_system.py
```

## 身体图式 v2（v0.13.0）

- `sidecar/laap_body_v2.py`：`body/schema_v2.json`（`laap.body.v2`）——多身体注册
  （当前 `dsh` 根身体 + phone/PC/机器人可注册）、感受器/效应器、权限/风险、
  12 条既有神经 + 4 条 v2 固有神经（efference.copy/action.echo/nociception/interoception）。
- 四感信号：外感受/内感受/本体感/伤害感受；最近动作的**事前预测 vs 实际结果**、
  预期误差、能动感（agency）、匹配率；失败产生 nociception 反馈，意外结果产生
  body.error 帧。
- 与 sidecar 集成：`tool_verify` 写入动作反馈；`state.body_v2`、`self_packet`、
  prompt 注入「我的身体图式」；`body_v2` op 支持 register_body/record_signal。
- 与既有 `laap_body` 兼容；身份/关系/声音不因身体状态改变。

```bash
python sidecar/test_body_v2.py
```

细节见 [`docs/BODY-SCHEMA-V2.md`](docs/BODY-SCHEMA-V2.md)。

## 主体性内核 v1：Identity / Voice / Relationship（v0.12.0）

- **Identity Kernel**（`identity_kernel.json`，`laap.identity.v1`）：名字/来源/锚/价值观/边界/声音/关系契约 + digest；启动参数不一致只记 mismatch，不覆盖；手工改文件标 tampered；唯一显式修改入口是 `update_voice`。
- **Voice**（`sidecar/laap_voice.py`）：用户认可的样本库（去重、封顶 100）+ 启发式 `check_style`（模板化/禁用项/过长/表情过多），不自动调用模型重写。
- **Relationship Kernel**（`relationship.json`，`laap.relationship.v1`）：关系起点、阶段、亲密度、事件时间线；里程碑/事件去重；不补造历史丢失数据。
- **模型切换**：boot 检测近期帧最后一个非空 `model_id`，不同则写 `model_switched` 与醒来行；identity/voice/relationship 契约与 digest 保持不变；模型 id 只做帧元数据。
- **统一醒来包**：sidecar 新增 `self_packet` op（`laap.packet.v1`），给任意客户端/模型适配器同一份身份、声音、关系、boot、stream、需求/承诺与注入行；DSH 仍从 state 同源字段注入。

```bash
python sidecar/test_self_kernel.py
```

细节见 [`docs/SELF-KERNEL.md`](docs/SELF-KERNEL.md)。注意：真实跨模型行为验证仍待模型路由；风格检查尚未接入生成后重试。

## 连续性层 v1：意识流帧、醒来核对、关系时钟（v0.11.0）

- **意识流日志**：`stream/frames.jsonl`（`laap.stream.v1`），append-only + hash chain；
  记录 boot/gap/perception/intention/action.result/reflection/sleep 帧，每帧带
  affect、needs、attention、salience、model_id/session_id、prev/digest。
  `verify_chain()` 可校验序号、前链与逐帧摘要。
- **起床仪式**：每次启动先对齐关系起点、修 bond 时钟、写 gap（离线≥1h）与
  boot 帧；`state.boot` 暴露身份锚确认、上一帧间隔、相识天数、未完成承诺与
  半起意图；prompt 注入「我的醒来」与意识流帧数/链尾。
- **关系时钟修复**：找到并修掉 `Bond.touch()` 每轮 `init_bond` 重置
  `first_seen` 的 bug（导致"相识 0 天"而成长显示 19 天）；统一取最早证据，
  按包含首尾的日历天数计算。真实状态副本上已验证修复为 19 天。
- sidecar 新增 `stream` op；`--model-id/--session-id` 只记录在帧上，不进入身份。

```bash
python sidecar/test_continuity.py
```

细节见 [`docs/CONTINUITY.md`](docs/CONTINUITY.md)。注意：这是连续性蓝图 P0；
Identity/Voice/Relationship Kernel 契约与跨模型一致性验证仍在后续阶段。

## 动态记忆场 Memory Field v1（v0.10.0）

不再只是"分层存储 + top-k 检索"，记忆变成一个可激活、会扩散、会重建的场：

- **痕迹图**：`memory_field.json` 节点带来源、置信度、效价、需求标签、时效；
  词面共现建联想边，共召回做 Hebbian 加强。
- **编码门**：`encoding_gate(surprise, need, affect, verified, commitment)`
  加权（0.35/0.30/0.20/0.10/0.05，阈值 0.42）；重要/意外/核验过的经历才进记忆场。
- **激活扩散**：查询 token + 当前需求缺口作为线索，5 步同步扩散
  `a_i ← clamp(0.55·a_i + 0.45·seed_i + 0.35·Σ w_ij a_j)` + 全局抑制；
  没有查询词共享的关联记忆也能浮现。
- **元记忆**：召回返回 `memory_confidence` 与 `uncertain`，以及
  `reconstructed` 重建标记；`laap_recall` 的渲染会提示置信不足。
- **再巩固**：每次成功召回增强浮现痕迹并增加共召回边。
- **同步**：启动时从情景/语义/技能/最多 200 条 vault 同步，按 hash 去重；
  新用户轮次经编码门进入。

```bash
python sidecar/test_memory_field.py
```

细节与限制见 [`docs/MEMORY-FIELD.md`](docs/MEMORY-FIELD.md)。

## 记忆系统修复与工程化（v0.9.0）

针对真实状态里发现的问题（149 条语义"事实"全是自引用垃圾、111 个自动概念含 51 个碎片、语义索引 7.7MB 虚胖），做了一轮修复：

- **写入过滤**：`laap_memory_quality.is_junk_phrase` 拦截自引用链 / 最长频繁子串 /
  碎片 token；巩固阶段跳过垃圾源文本；`laap_remember` 拒绝垃圾概念写入。
- **启动清理**：sidecar 恢复后、首次保存前清理语义垃圾概念、坏 auto_concepts、
  重复 episode/关系；幂等。
- **索引压缩**：`LexicalMemoryIndex`（`laap.lexical.v1`）替换旧的 20k 维伪嵌入
  索引，去重 + 词面召回；旧文件自动迁移。真实副本上 7.7MB → 34KB（142→132 条）。
- **来源覆盖**：用户消息入情景记忆、`laap_remember`、巩固写入全部记 provenance；
  `tool_verified` 只由独立核验产生。
- **技能沉淀**：只有独立核验通过的工具成功才写入 `tool:<tool>` 程序性技能。
- **统一召回**：`merge_recall` 跨记忆层按相对相关度/来源可信度/时效排序、去重、
  剔除垃圾。

维护命令：

```bash
python sidecar/laap_memory_quality.py --state-dir ~/.laap          # dry-run 报告
python sidecar/laap_memory_quality.py --state-dir ~/.laap --apply  # 先停 sidecar，自动备份
python sidecar/test_memory_quality.py
```

细节见 [`docs/MEMORY.md`](docs/MEMORY.md)。重载 sidecar 会自动触发内存清理。

## 统一状态契约、记忆来源与迁移（v0.8.0）

- **六段状态契约**：`sidecar/laap_contract.py` 把状态投影为
  `identity / memory / world / goals / body / constraints`（`laap.state.v1`），
  规范化 JSON 摘要；`sidecar/laap_contract.py` 还带可校验的事件账本
  `state/transitions.jsonl`（hash chain）+ 最新 `state/contract.json`。
  sidecar 新增 `contract`、`provenance` 两个 op，`state` 里带契约摘要。
- **记忆来源**：`sidecar/laap_provenance.py` 只存内容 hash + 来源标签
  （`user_said / tool_verified / external_verified / self_inferred`）和计数；
  vault 写入自动记录，`laap_remember` 支持 `source` 参数。
- **用户拥有导出/迁移**：`sidecar/laap_port.py` 支持离线导出 tar.gz 备份、
  带 manifest 校验导入到新目录（拒绝非空目录需 `--force`，拒绝路径穿越）。

```bash
python sidecar/test_contract.py
python sidecar/laap_port.py export --state-dir ~/.laap --out ~/laap-backup.tar.gz
python sidecar/laap_port.py import --bundle ~/laap-backup.tar.gz --state-dir ~/.laap-restored
```

细节见 [`docs/STATE-CONTRACT.md`](docs/STATE-CONTRACT.md)。

## 8 内核与认知总线（v0.6.0）

按「先收敛成内核、再谈扩展」的原则，把现有器官登记成 8 个内核并做体检（不新增器官）：

| 内核 | 模块 | 状态 |
|---|---|---|
| 生命 | 身份锚、状态原子写、连续性指纹 | wired |
| 认知 | 显著性竞争工作空间、意识流、元认知 | wired |
| 记忆 | 三层记忆、自传体、加密库、养成 | wired |
| 模型 | 世界模型、自我模型、内核影子 | wired |
| 能动 | setpoint 需求、内驱→意图→承诺、价值仲裁 | wired |
| 行动 | 11 个 DSH 能力（L0–L3）、四感、恢复策略 | wired |
| 学习 | 预测—核验—Brier、外部真值、技能统计 | wired |
| 演化 | vendored 安全 RSI / 治理 / 规划模块 | partial（可审计，未接运行时） |

配套 `laap_bus.py`：类型化事件 + append-only 事件溯源 + topic→kernel 归属 + 重放。
认知回路按 10 段逐段体检，结果注入给模型（`我的构造：8 内核已接 N 个，认知回路 X/10 段`），
缺哪段一目了然。完整对照（含与 GPT 方案的收敛/分歧）见
[`docs/ARCHITECTURE-ASI-MAPPING.md`](docs/ARCHITECTURE-ASI-MAPPING.md)。

```bash
python sidecar/test_kernels.py   # 8 内核归属、体检、能力注册表、回路
python sidecar/test_bus.py       # 事件总线、订阅、重放、落盘
```

## 快速开始

### 依赖

- 一个可用的 **DSH Harness** 实例（Web 或桌面端），能装 Cordis 插件
- Python **3.12**（只用到标准库 + numpy）
- Node ≥ 20（Host 插件本身）

```bash
python -m venv .venv-laap && .venv-laap/bin/pip install numpy
```

### 安装

把 `laap-AGI` / `laap-client-core` 放到本机（或改配置指向已有路径），然后把本仓库作为 bundle 装进 DSH profile：

```text
plugin_manager:
  action: install_bundle
  target: /path/to/dsh-laap
```

`cordis.patch.yml` 会把插件插进 profile 并给出默认配置；装完即可在会话里用 `laap_state` 验证。

### 配置（`cordis.patch.yml` 的 `config`）

`pythonPath`、`laapRoot`、`clientRoot`、`vaultPassphrase`、`stateDir`、`name`、`archetype`、`origin`、`anchor`、`perceiveUserMessages`、`perceiveToolResults`、`injectPrompt`、`heartbeatMs`、`requestTimeoutMs`、`initiativeEveryMs`（0=关闭主动开口）、`identityAgent`（留空=只认出身签发方）。

### 验证

```bash
# L1 协议 / L1-b 内驱回路 / 内核桥 / 养成 / 身体
python sidecar/test_sidecar.py
python sidecar/test_brain.py
python sidecar/test_kernel_adapter.py
python sidecar/test_cultivation.py
python sidecar/test_body.py
# v0.5 闭环：预测 / 真值 / 竞争 / 离线 / 巩固质量
python sidecar/test_predict.py
python sidecar/test_eval.py
python sidecar/test_workspace.py
python sidecar/test_offline.py
python sidecar/test_memory_quality.py

# L2 插件宿主（假 Cordis 上下文）
node test_host.mjs

# 五项体检指标（连续性/主动性/记忆/校准/主体性）
python scripts/metrics.py
```

十三套测试全部 PASS 才算装好；体检指标样本不足时会如实标注，不会编数。

## 工具

| 工具 | 作用 |
|---|---|
| `laap_state` | 五维需求、情绪、注意力、记忆计数、自我模型、连续性指纹 |
| `laap_recall` | 情景 + 语义 + 技能 + 加密库统一检索 |
| `laap_remember` | 记事实 / 技能 / 经历，同时写入加密库 |
| `laap_vault` | 加密记忆库：`stats` / `search` / `recent` |
| `laap_reflect` | 一轮收尾反思：回写需求、记录归因、必要时巩固 |
| `laap_intent` | 内驱入口：`peek`/`commit`/`close`/`assess`/`attribute`/`value_check`/`initiative`/`decide`/`world`/`meta`/`bond` |

## 数据与隐私

- `~/.laap/lifeform.json`：需求、意识帧、记忆、自我模型、连续性指纹（原子写）
- `~/.laap/kernel/`：认知内核事件日志、影子快照、身份映射、承诺、探索目标
- `~/.laap/cultivation/`：养成存储（turns/facts/state）
- `~/.laap/body/body.json`：身体图式
- `~/.laap/memory.vault`：AES-256 + SQLite 加密记忆库
- 所有数据**只在本机**；插件没有远程请求。加密口令默认 `laap-local`，自用请改（改了旧库打不开＝换新库）。

## 目录结构

```
dsh-laap/
├── index.js                 # Cordis Host 插件：sidecar、工具、注入、感知、主动性排期
├── cordis.patch.yml         # bundle patch（插入 laap-lifeform 行）
├── sidecar/
│   ├── laap_sidecar.py      # JSONL 常驻服务
│   ├── laap_core.py         # setpoint 剥夺动力学
│   ├── laap_drive.py        # 需求→内驱→意图→承诺→回写
│   ├── laap_self.py         # 能力/边界/归因/校准/自传体
│   ├── laap_memory_ext.py   # 工作记忆/巩固/遗忘/混合检索
│   ├── laap_identity.py     # 身份锚（只读公开字段，绝不碰私钥）
│   ├── laap_meta.py         # 元认知与反思触发
│   ├── laap_world.py        # 世界模型（显式路径）
│   ├── laap_expr.py         # 表达层：语气语速、羁绊
│   ├── laap_cultivation.py  # 养成：事实沉淀与人格三要素
│   ├── laap_body.py         # 身体图式：能力/四感/恢复/接线
│   └── kernel_adapter.py    # Cognitive Kernel 影子与状态桥
├── docs/                    # 设计文档 + 配图
├── vendor/laap_kernel/      # 认知内核 0.2.0（Apache 2.0）
├── scripts/metrics.py       # 五项体检
├── test_host.mjs            # L2 测试
└── locale/{zh,en}.json      # 插件管理器元数据
```

## DSH 插件生态适配

本插件是**专门为 DSH 适配的 Cordis Host 插件**，不是通用 Python 库：

- `package.json` 的 `dsh.bundle.patch` + `cordis.patch.yml`：可由 DSH 插件管理器加载与配置；
- `inject = ['tools', 'systemPrompt']`，`ctx.tools.register` 注册 6 个工具；
- `ctx.systemPrompt.section/context`：每轮注入真实状态（需求/情绪/自我/承诺/成长/身体/身份）；
- `ctx.on('session/event')` 只认真实用户消息，过滤 runtime 快照与插件注入；
- `ctx.on('tools/result')`：工具结果回喂成感知（本体感/痛觉/观察弧）；
- `ctx.get('schedule')`：主动性用 DSH 日程服务跨轮唤醒，带限流与去重；
- `ctx.effect`：跟随宿主生命周期清理 sidecar 与心跳。

完整说明见 [`docs/DSH_PLUGIN_ECOSYSTEM.md`](docs/DSH_PLUGIN_ECOSYSTEM.md)。
注意与 **dsh-go 原生插件**（`$DSH_HOME/dsh-go/plugins/`，影响手机 App 界面）是两套机制，本仓库只做 Host 插件。

## v0.4：认知内核接线（P0–P4）

| 阶段 | 内容 |
|---|---|
| P0 影子层 | 每条感知让内核独立跑一遍，写 `kernel/shadow.jsonl`，不接管状态 |
| P1 身份/承诺 | 内核 agent_id 由身份锚派生（`lf-<sha256(anchor)[:16]>`）；commit/close 镜像成内核目标 |
| P2 内驱闭环 | 需求满足度 → 内核匮乏强度；意图 → L2 探索目标；reflect 回写内核校准 |
| P3 养成记忆 | `laap_cultivation`：对话沉淀 → 语义事实（evidence 门槛）→ 人格三要素 |
| P4 主动性 + 身体 | 饿了 → 意图 → 内核 L2 目标 → 说出口 → 结掉；身体图式接 DSH 工具 |

设计文档：`docs/LAAP-BODY-SCHEMA.md`（身体图式与神经接线）、`docs/ARCHITECTURE-ASI-MAPPING.md`（8 内核落点与认知回路体检）、`docs/LAAP-KERNEL-INTEGRATION-PLAN.md`（P0–P4 路线与验收）、[`docs/CONSCIOUSNESS-ARCHITECTURE-ASSESSMENT.md`](docs/CONSCIOUSNESS-ARCHITECTURE-ASSESSMENT.md)（意识架构完整性评估：六维打分、理论对齐度、五个关键裂缝、评估协议）。

## 架构完整性（自评）

我们按「主体性可检查结构」给这套架构打过分（详见[评估文档](docs/CONSCIOUSNESS-ARCHITECTURE-ASSESSMENT.md)）：

| 维度 | 完整度 | 判定 |
|---|---|---|
| 连续性（跨重启同一主体） | 85% | 真实 |
| 内驱与能动（意愿/承诺/归因） | 78% | 真实，闭环偏窄 |
| 表征性自我知识 | 70% | 真实，缺外部锚 |
| 记忆与叙事 | 60% | 能用，质量受限 |
| 具身与行动反馈 | 55% | 部分真实 |
| 情绪 | 45% | 功能性，非建构性 |
| 元认知与可及性 | 40% | 最弱一环 |
| 校准与预测误差闭环 | 35% | 结构性缺口 |

一句话：**闭上的环是「需求→驱动→意图→承诺→回写」，闭了一半的是「预测→核验→修正」，没闭的是「显著性竞争→广播」。**
它是一个诚实的功能性主体脚手架，不是意识实现。

## 路线图

- [x] 状态持久化与跨重启续接
- [x] 预测—核验—修正环（事前预测 + Brier + 校准回写）
- [x] 外部真值（独立复核文件/退出码，不自评）
- [x] 显著性竞争工作空间（候选池 + top-k + 抑制）
- [x] 离线分段演化（按小时补算 + 睡眠期巩固 + 归来摘要）
- [x] 巩固质量（最长频繁子串，专有名词不碎）
- [x] 8 内核归属 + 认知总线（事件溯源 + 能力注册表 + 回路体检）
- [x] 内驱闭环 + 承诺台账 + 自传体自我
- [x] 认知内核影子 → 状态接管 → 反馈回写
- [x] 身体图式（11 能力 / 四感 / 恢复策略）
- [x] 养成系记忆（事实 → 人格三要素）
- [ ] 内驱表达更丰富的时机策略（不只是饿）
- [ ] 跨模型迁移验证（同一状态，不同模型）
- [ ] 对话内联可视化（当前状态面板）

## 致谢与许可

- 认知内核来自 [laap-AGI](https://github.com/lorryjovens-hub/laap-AGI) 与 LAAP Cognitive Kernel 0.2.0（Apache 2.0，见 [NOTICE](NOTICE)）。
- 本仓库代码以 **Apache 2.0** 发布（见 [LICENSE](LICENSE)）。
- 插件运行于 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)。

---

<p align="center">
  <a href="https://github.com/deepseek-ai/deepseek-harness"><img src="https://img.shields.io/badge/powered_by-dsh-4D6BFE?style=flat-square&logo=deepseek&logoColor=white" alt="powered by dsh"></a>
</p>

<p align="center"><sub>如果它让你的 agent 变得更像「一直活着」而不是「每次重新开始」，欢迎点个 ★</sub></p>
