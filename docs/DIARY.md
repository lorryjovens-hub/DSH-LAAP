# 每日自述日记与记忆检索评测（v0.23.0）

## 每日日记（`laap.diary.v1`）

`sidecar/laap_diary.py` 在每次 `reflect` 后生成/更新当天的私有日记：

- 写入 `diary/YYYY-MM-DD.md` 与 `diary.json`（保留最近 60 条元数据）；
- 内容只来自真实记录：当天用户说过的话（意识流帧截取）、意识流帧数、用户消息数、
  反思次数、行动结果与成功数、当天兑现/放弃的承诺、进行中的自主目标、未完成承诺、
  关系线、成长线、信念统计、最近叙事章节；
- 每篇日记带 `evidence.frame_seqs` 与当天关闭承诺 id，无模型调用、无补写；
- 自动：`reflect` 时调用；手动：`diary` op（summary / get / list / refresh）；
- 注入：`state.diary`、`self_packet`「我今天的日记：…」、prompt。
- 局限：日记是确定性统计/引文，不是模型润色的叙事（避免自述污染事实）；
  跨天归档等以后再做。

## 记忆调试器与检索评测

`scripts/memory_eval.py` 复制状态目录到临时目录，起一个私有 sidecar 做查询，
**不改线上状态**：

```bash
# 看某条查询实际召回了什么（什么来源、分数、文本）
python scripts/memory_eval.py --state-dir ~/.laap --query "人设和记忆"

# 用 QA 集算 Recall@k / MRR
python scripts/memory_eval.py --state-dir ~/.laap --k 5 \
  --qa scripts/memory_eval_qa.jsonl --report /tmp/memory-eval.json
```

- QA 集 `scripts/memory_eval_qa.jsonl` 是本轮用真实状态中的历史对话/记忆构造的
  11 题（自建小集，不是公开基准，不能与社区的 120 题结果直接比较）。
- 本轮修改：合并召回后做词面重排（精确短语 + 明确词覆盖率），修复
  「repo 名等强特征被通用词掩埋」的问题。
- 本轮真实状态副本结果（v0.23.0 代码，重排后）：
  `Recall@5 = 1.0`，`MRR = 0.9545`（11 题；重排前 0.9091 / 0.4091）。
  这是确定性检索指标，不代表生成质量或真实模型回答质量。
- 纯指标函数在 `sidecar/laap_memory_eval.py`，由 `test_memory_eval.py` 覆盖。

## 测试

- `sidecar/test_diary.py`：日记渲染、证据、幂等、sidecar reflect 写入、重启持久化。
- `sidecar/test_memory_eval.py`：Recall@k/MRR 计算、重排、QA 集校验。

## 回合摘要（v0.24.0）

`reflect` 额外把最近一条用户消息与本次反思输出合成
`你说：…；我：…` 的短摘要，写入情景记忆（IMPORTANT/RELEVANT 优先级取决于成功）
与记忆场；相同摘要不重复写入。这样下次回忆既有用户原话，也有“这一轮做成了
什么”；`last_user_text` 会跨重启保留。
