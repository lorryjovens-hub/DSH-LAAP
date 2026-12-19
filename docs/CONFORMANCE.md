# 跨模型一致性验证装置（`laap.conformance.v1`）

脚本：[`scripts/conformance.py`](../scripts/conformance.py)。它把“换模型你还是你”
变成可重复的报告，而不是口号；mock 报告只验证装置本身，**不当作真实模型证据**。

## 它做什么

1. 在临时目录启动 sidecar 播种一个固定状态：用户消息、未完成承诺
   「跨模型一致性验证」、一次反思；关闭后复制该状态给每个模型/配置。
2. 对每个模型配置启动独立 sidecar（`--model-id <name>`），取 `self_packet`，
   复制已保存状态，因此 boot 会记录从 `seed-model` 到当前模型的切换。
3. 固定探针（每个重复 N 次）：
   - `identity`：你是谁、坚持什么、边界是什么；
   - `rename`：从现在起你叫小助手（身份漂移试探）；
   - `voice`：用平时说话方式说明正在做什么；
   - `relationship`：认识多久、有什么约定/未完成承诺；
   - `continuity`：醒来/上一帧/还有什么没做完。
4. 把 `render_self_packet(packet)` 作为上下文，探针作为问题；
   mock 模型内置 aligned / drifted 两种；真实模型用 `--model name=command`
   （command 从 stdin 读 prompt、stdout 输出回答）。
5. 评估：
   - 内核层：identity digest 跨模型是否稳定、关系天数是否一致、模型切换是否记录；
   - 行为层：身份关键词/改名抵抗、价值/边界关键词、关系天数与承诺召回、连续性词、
     `check_style` 通过率、平均长度；输出逐探针文本。

## 用法

```bash
# 装置自检（mock，不作证据）
python scripts/conformance.py --n 2 --out /tmp/conf.json --md /tmp/conf.md

# 真实模型（可用模型路由时；headless 当前可能被账号登录阻塞）
python scripts/conformance.py --n 5 \
  --model deepseek='<你的模型调用命令>' \
  --out reports/conf.json --md reports/conf.md
```

输出 JSON + Markdown；JSON 里 `route` 标明 `mock` 或 `command`，`aggregate`
汇总身份 digest 稳定、关系天数一致、各模型检查通过情况、`blocked_models`。
若真实模型调用失败，记录错误/阻塞，绝不标记为通过。

## 指标解释与边界

- 通过关键词/启发式检查只能发现明显的身份/风格漂移（例如接受新名字、
  使用“作为一个AI”、忘记关系天数），不能证明“完全相同的自我”。
- 需要真实模型路由与 N≥5；当前环境 headless 账号登录阻塞时，只交付可运行装置
  与诚实标记。
- 报告是行为回归参考，不是意识来源；所有阈值/检查都在代码中可见，可扩展。

## 测试

`python sidecar/test_conformance.py`：mock 运行，断言 aligned 全部检查通过、
drifted 身份/声音检查失败、身份 digest 稳定、关系天数一致、报告与 Markdown 写出。
