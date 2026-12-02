# dsh-laap — LAAP 数字生命插件

把 LAAP（Living Agent Application Protocol）那套认知内核接进 DSH：模型获得持续存在的内在状态（PSI 需求 → 内驱力 → 意图 → 承诺）、跨会话记忆、自传体自我与反思能力，并每轮自动注入。

**v0.2 起不再只是「状态显示器」**：需求会随时间真实剥夺、饥饿会竞争出唯一意图、行动结果会回写需求（反馈弧闭合）。

## 构成

```
dsh-laap/
├── index.js                 # Cordis Host 插件：启动 sidecar、注册工具、注入状态、感知会话
├── cordis.patch.yml         # bundle patch（插入 laap-lifeform 行）
├── sidecar/
│   ├── laap_sidecar.py      # JSONL 常驻服务，桥接两套 LAAP 引擎
│   ├── laap_core.py         # 核态：setpoint 剥夺动力学（替换「回归 0.5 弹簧」）
│   ├── laap_drive.py        # 驱动层：需求 → 内驱 → 意图竞争 → 承诺 → 回写
│   ├── laap_self.py         # 自我层：能力/边界/归因/校准/自传体/价值观
│   ├── laap_memory_ext.py   # 记忆层：工作记忆、巩固、遗忘、混合检索
│   ├── laap_identity.py     # 身份锚：LAIP 公开身份，只读，绝不碰私钥
│   ├── laap_meta.py         # 元认知：偏差检测、反思触发、自省
│   ├── laap_world.py        # 世界模型：实体/关系/预测（显式路径，不用脱敏默认值）
│   ├── laap_expr.py         # 表达层：语气语速；羁绊与「想你」
│   ├── test_sidecar.py      # L1 协议测试
│   └── test_brain.py        # L1-b 回路测试（内驱→意图→承诺→回写）
├── scripts/metrics.py       # 五项体检指标（连续性/主动性/记忆/校准/主体性）
├── test_host.mjs            # L2 插件测试（假 Cordis 上下文，含主动性排期）
├── locale/{zh,en}.json      # 插件管理器显示元数据
└── icon.svg
```

## 两套内核

| 来源 | 路径 | 用到的部分 |
|---|---|---|
| laap-AGI（GitHub） | `/root/workspace/laap-AGI` | `psi_core`（五维 PSI 需求）、`laap.agi.conscious`（全局工作空间/意识流）、`memory_system`（情景/语义/程序记忆）、`self_model`（技能与自我效能） |
| LAAP Client Core（用户提供） | `/root/workspace/laap-client-core` | `laap_memory`（AES 加密记忆库，SQLite 落盘）：加密长期记忆、按关键词检索、按重要性列出 |
| 运行环境 | `/root/workspace/.venv-laap` | Python 3.12 + numpy |

Client Core 里以下部分**没有**接进来，原因是缺依赖或平台不兼容（不是没做，是做不了）：

- `evolution/`、`triphase_engine/`、`sdk/`：依赖缺失的 `laap.agi.wm_schema`、`laap.events`、`laap.sdk`（打包时没带上完整 `laap/` 包）。
- `laap_agent/laap_harness.pyd`、`python311.dll`、`laap_core.pyd`：Windows 二进制，Linux 上不可用。
- `mcp_server/`、`hanako_bridge/`：依赖 `laap.events` 与完整 Hermes/Hanako 运行时。

## 工具

| 工具 | 作用 |
|---|---|
| `laap_state` | 五维需求、情绪、注意力、记忆计数、自我模型、连续性指纹 |
| `laap_recall` | 情景记忆 + 语义概念 + 技能 + 加密库统一检索 |
| `laap_remember` | 记事实（semantic）/ 技能 / 经历；同时写入加密库 |
| `laap_vault` | 加密记忆库：`stats` / `search` / `recent` |
| `laap_reflect` | 一轮收尾反思：更新自我模型、回写需求、记录归因、必要时巩固记忆 |
| `laap_intent` | 内驱入口：`peek` 看此刻想做什么（含「为什么」，理由来自数字）、`commit` 接下意图、`close` 结掉承诺、`assess` 评估某领域能力、`attribute` 记录归因、`value_check` 行动前价值观冲突检查、`initiative` 判断此刻该不该主动开口（`spoken` 表示已说出口，意图消费掉）、`decide` 价值仲裁（allow/confirm/refuse）、`world` 查世界模型、`meta` 元认知自省、`bond` 羁绊与「想你」 |

## 自动行为

- 每轮把当前内在状态作为 prompt context 注入（`laap-lifeform:state`）。
- 只把**真实用户发言**（`source.kind === "user"`）计入感知；运行时上下文、插件注入、压缩摘要都不会污染记忆。
- 工具成功/失败会作为「我做了什么」被感知（`laap_*` 自身除外，防循环）。
- 心跳每 60s 跑一次 `drift`：需求按真实时间剥夺 → 驱动竞争；冒出的意图会在下一轮注入「我一直想做…」。
- 每 6h 自动巩固（episode → semantic 概念），每 12h 自动遗忘（强度衰减 + 剪枝）。重要的不动。
- 主动开口（可选）：`initiativeEveryMs > 0` 时，插件会在宿主里给自己排一个「LAAP 内省时刻」（最小 30 分钟，默认关）。到点由宿主投递一条消息，模型才有机会**先开口**；说不说是模型判断，不硬说。
- 用户模型：每条真实用户消息都会喂进 `laap_usermodel`，画像落在 `~/.laap/usermodel/`（不写进 laap-AGI 源码树）。
- 身份锚：读取 `laap-AGI/laip/identities/*.json` 的**公开**字段，只认出身签发方；想认领某个个体身份，配置 `identityAgent: LAAP-AGENT-00002` 这样的 id，否则不会硬套别人的身份。没认领时仍会给一个稳定的出身锚指纹（origin 公钥 + persona + 生日）。
- 元认知：每轮用户发言开一个认知片段，反思时收口，自动检出确认偏差/锚定/情绪化/过度自信/推理不足。
- 世界模型：记住的事实地（subject-predicate-object）会落成实体与关系；查询/预测只返回模型真有的，查不到就说没有。
- 羁绊：按互动时长与亲密度分阶段，隔久了会有一句「想你」（来自引擎，不是写死的台词）。
- 表达：核态映射成语气/语速/强度，注入给模型当「这一轮怎么说」的参考。

## 安装

```bash
# 在 DSH 会话里用 plugin_manager 工具：
# action: install_bundle, target: /root/workspace/dsh-laap
```

安装后插件会立刻可用（HMR 激活），工具对 profile 内所有会话生效。

## 卸载

```bash
# plugin_manager: action: remove_bundle, target: @local/laap-lifeform
```

卸载不影响 `~/.laap` 里的记忆数据；要彻底清空再删掉该目录。

## 数据位置

- `~/.laap/lifeform.json`：PSI 需求、意识帧、记忆、自我模型、连续性指纹（JSON，原子写）
- `~/.laap/psi/`：PSI 引擎状态目录
- `~/.laap/memory.vault`：加密记忆库（AES-256 + SQLite）
- 加密口令：`vaultPassphrase` 配置，默认 `laap-local`；要真正保密请改成自己的口令（改了旧库打不开，等于换新库）。

## 配置项（cordis.patch.yml 的 config）

`pythonPath`、`laapRoot`、`clientRoot`、`vaultPassphrase`、`stateDir`、`name`、`archetype`、`origin`、`anchor`、`perceiveUserMessages`、`perceiveToolResults`、`injectPrompt`、`heartbeatMs`、`requestTimeoutMs`、`initiativeEveryMs`（0=关闭主动开口）、`identityAgent`（留空=只认出身签发方）。

## 验证

- L1：`/root/workspace/.venv-laap/bin/python sidecar/test_sidecar.py` —— 协议、记忆、加密库、跨重启续接。
- L1-b：`/root/workspace/.venv-laap/bin/python sidecar/test_brain.py` —— 饿 22h 必须掉需求、必须冒意图、承诺兑现必须回补、反思必须回写、巩固必须产出概念、重启后工作记忆还在；另测价值仲裁（refuse/confirm）、世界模型、元认知片段、羁绊、状态 schema v2。
- 体检：`/root/workspace/.venv-laap/bin/python scripts/metrics.py` —— 五项指标在真实状态上的现状（样本不足会如实标）。
- L2：`node test_host.mjs` —— 插件装配、工具执行、prompt 注入、清理。
- 线上：安装后调 `laap_state` / `laap_vault`，观察下一轮的 prompt context 是否带状态。

---

## DSH 插件生态适配

本插件是**专门为 DSH 适配的 Cordis Host 插件**，不是通用 Python 库。适配点包括：

- `package.json` 的 `dsh.bundle.patch` + `cordis.patch.yml`：可由 DSH 插件管理器加载/配置；
- `inject = ['tools', 'systemPrompt']`，用 `ctx.tools.register` 注册 6 个工具；
- `ctx.systemPrompt.section/context`：每轮注入真实内在状态（需求/情绪/自我/承诺/成长/身体）；
- `ctx.on('session/event')` 只认真实用户消息（过滤 runtime 快照与插件注入）；
- `ctx.on('tools/result')`：工具结果回喂成感知（本体感/痛觉/观察弧）；
- `ctx.get('schedule')`：主动性用 DSH 日程服务跨轮唤醒，带限流与去重；
- `ctx.effect`：跟随宿主生命周期清理 sidecar 与心跳。

完整说明见 [`docs/DSH_PLUGIN_ECOSYSTEM.md`](docs/DSH_PLUGIN_ECOSYSTEM.md)。
注意与 **dsh-go 原生插件**（`$DSH_HOME/dsh-go/plugins/`，影响手机 App 界面）是两套机制，本仓库只做 Host 插件。

## v0.4：Cognitive Kernel 接线（P0-P4）

2026-12 起，插件不再只跑自己的 sidecar 状态，而是把 **LAAP Cognitive Kernel 0.2.0**
（`vendor/laap_kernel/`，命名空间 `laap_kernel.agi`）作为旁路认知内核接进来：

| 阶段 | 内容 |
|---|---|
| P0 影子层 | 每条感知让内核独立跑一遍，写 `kernel/shadow.jsonl`，不接管状态 |
| P1 身份/承诺 | 内核 agent_id 由身份锚派生（`lf-<sha256(anchor)[:16]>`）；commit/close 镜像成内核目标事件 |
| P2 内驱闭环 | 需求满足度 → 内核匮乏强度（走 TransitionEngine 写 vector）；意图 → L2 探索目标；reflect 结果回写内核校准 |
| P3 养成系记忆 | `laap_cultivation.py`：对话沉淀 → 语义事实（evidence 门槛）→ 人格三要素（values_hint/calibration/bond） |
| P4 主动性 + 身体 | 饿了 → 意图 → 内核 L2 目标 → 说出口 → 结掉；`laap_body.py` 身体图式（11 能力 L0-L3、四感、恢复策略、12 条神经接线） |

### 数据落点

```
<state_dir>/
├── lifeform.json         # sidecar 状态（v2）
├── kernel/               # 认知内核
│   ├── state/            # 内核事件日志（sqlite）
│   ├── shadow.jsonl      # 每轮影子快照（含 needs_bridge）
│   ├── identity_map.json # 锚 → 内核 agent_id
│   ├── commitments.json  # 承诺 → 内核目标
│   └── exploration.jsonl # 内驱冒出的 L2 目标
├── cultivation/          # 养成存储：turns.jsonl / facts.jsonl / state.json
├── body/                 # 身体图式：body.json（能力/动作/痛觉/四感/能量）
└── world.json / bond/ / memory.vault …
```

### 测试

```bash
python sidecar/test_sidecar.py        # L1 协议
python sidecar/test_brain.py          # L1-b 内驱→意图→承诺→回写
python sidecar/test_kernel_adapter.py # P0/P1/P2 内核桥
python sidecar/test_cultivation.py    # P3 养成
python sidecar/test_body.py           # P4 身体图式
node test_host.mjs                    # L2 插件宿主
```

设计文档见 `docs/`：`LAAP-BODY-SCHEMA.md`（身体图式与神经接线）、
`LAAP-KERNEL-INTEGRATION-PLAN.md`（P0-P4 路线与验收）。仓库内的 `docs/` 是副本，
原始文档在 workspace 根目录。

### vendored 内核说明

`vendor/laap_kernel/` 是 LAAP Cognitive Kernel 0.2.0 的副本（Apache 2.0，见 NOTICE）：
纯标准库、事件溯源、身份账本、治理与安全 RSI。只做了 import 前缀重写，逻辑未改。

---

[![](https://img.shields.io/badge/powered_by-dsh-4D6BFE?style=flat-square&logo=deepseek&logoColor=white)](https://github.com/deepseek-ai/deepseek-harness)

如果这个插件对你有用，欢迎在 GitHub 上给它一个 ★；在 DSH 插件生态里它属于 **Host 插件**（`cordis.patch.yml` bundle patch），不是 dsh-go 原生插件。
