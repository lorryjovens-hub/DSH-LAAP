# 信念维护 v1（`laap.beliefs.v1`）

记忆不只是“存文本”，还要能处理**事实被更新、来源不一致、时间有效性**。
`sidecar/laap_beliefs.py` 提供最小的信念修订层（truth maintenance）：

## 数据模型

`beliefs.json` 中每条信念：
- `subject / predicate / object`（内容经过脱敏）
- `source`（`user_said > external_verified > tool_verified > self_inferred` 权威序）
- `confidence`、`verified`、`evidence_count`
- `valid_from / valid_until`（时间有效性）
- `status`：`active / superseded / conflict / retracted`
- `superseded_by / supersedes / conflicts`（修订与冲突关系）

## 规则

- **同主语同谓词、相同宾语**：加强置信度/证据数，不新建重复信念。
- **功能性谓词**（名字/昵称/生日/位置/地址/身份等，见
  `FUNCTIONAL_PREDICATES`）不同宾语时：
  - 新来源权威 ≥ 已有效来源 → 旧信念 `superseded`（写 `valid_until`、`superseded_by`），
    新信念 `active` 并记 `supersedes`；
  - 新来源更弱 → 新信念记为 `conflict`，不覆盖旧有效事实，并双向记录冲突；
  - 用户说（权威 4）高于工具/自推断，但外部核验仍低于用户直接陈述——
    这是产品选择：不因“外部资料”覆盖用户明确更正，除非用户自己更新。
- **非功能性谓词**（如 `喜欢`）：允许多个宾语共存，不误判矛盾；
  需要时可用 `functional=true` 显式要求单值。
- **撤回** `retract`：写 `valid_until`、状态 `retracted`，保留历史。
- **时间查询** `as_of(ts)`：按有效区间重建当时有效的信念（历史可回溯）。
- 内容进入存储前经过 `laap_redact.redact_sensitive`。

## 接口与集成

- 初始化：`BeliefStore(state_dir / "beliefs.json")`，sidecar 启动时加载。
- `remember(kind=fact)` 会自动 `assert_fact`（使用传入 source；默认
  `self_inferred` 若与用户事实冲突只会形成待裁决冲突，不会覆盖）。
- `state.beliefs` / `self_packet.state.beliefs` / prompt「我的信念」+
  「未裁决信念冲突」；boot 若存在冲突会在醒来行提示数量。
- 冲突会作为动态系统的工作空间候选（`belief_conflict`），可能进入注意焦点。
- sidecar op `beliefs`：`summary / list / assert / retract / as_of / conflicts`。

## 测试

`python sidecar/test_beliefs.py`：同宾语加强、功能谓词替换、时间区间
`as_of`、弱来源冲突不覆盖、强来源更正、非功能谓词共存、撤回、持久化、
脱敏，以及 sidecar `remember`/`beliefs` 集成。

## 边界

- 谓词功能性是静态表 + 可选参数，不是语义理解；未来可由模型/用户标注或学习。
- 冲突只做记录/展示，不会自动向用户提问或自动裁决。
- `remember` 只对显式 fact 写入信念；自由对话不会自动抽取结构化信念。
