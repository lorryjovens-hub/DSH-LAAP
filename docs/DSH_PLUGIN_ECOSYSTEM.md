# 这个插件在 DSH 插件生态里的位置

> 本文件回答一个问题：dsh-laap（laap-lifeform）不是通用 Python 库，它**专门为 DSH 适配**。
> 下面列的是代码里真实存在的 DSH 挂点，不是设想。

## 1. 身份：Cordis Host 插件

- `package.json` 里 `"dsh": { "bundle": { "patch": "./cordis.patch.yml" } }`：声明自己是可被 DSH
  插件管理器加载的 bundle patch。
- `cordis.patch.yml`：一段 `insert`，把 `laap-lifeform` 插进 profile，配置项就是插件行为
  （pythonPath / laapRoot / clientRoot / stateDir / heartbeatMs / initiativeEveryMs / identityAgent）。
- `inject = ['tools', 'systemPrompt']`：用 DSH 的服务注入，拿到工具注册与系统提示写入权。
- `ctx.effect(() => () => ...)`：跟随宿主生命周期注册清理（计时器、sidecar 子进程）。

## 2. 提示注入：每轮把「她此刻的样子」写进系统提示

- `ctx.systemPrompt.section({ name, order, text })`：一段静态说明（她是什么、工具怎么用）。
- `ctx.systemPrompt.context({ name, order, text })`：**每轮动态状态**——需求、情绪、注意力、
  自我模型、边界、承诺、成长线、身体图式、身份锚、连续性指纹。
- 注入内容全部来自 sidecar 的真实状态，没有一条是写死的台词。

## 3. 工具面：给模型 6 个调用入口

| 工具 | 作用 |
|---|---|
| `laap_state` | 看完整内在状态 |
| `laap_recall` / `laap_remember` / `laap_vault` | 记忆检索 / 记事 / 加密库 |
| `laap_reflect` | 收尾反思（回写需求/校准/自传） |
| `laap_intent` | 内驱意图：peek / commit / close / assess / attribute / …（P1 起接内核目标） |

工具返回的是 DSH 工具结果（text），可以进上下文，也可以被宿主 UI 展示。

## 4. 感知：被动监听 DSH 事件

- `ctx.on('session/event')`：只认 `user/message` 且 `source.kind === 'user'` 的真实人话；
  runtime-context 快照、插件注入、压缩摘要都会以 user/message 形式出现，必须过滤掉，
  否则她会把系统注入当成用户说话。
- `ctx.on('tools/result')`：工具执行结果（成功/失败）回喂成一次「感知」，进入身体图式的
  本体感/痛觉与内核的观察弧。
- 每 60 秒心跳（`heartbeatMs`）调 sidecar `drift`：没人说话时需求照样演化、内驱照样竞争。

## 5. 主动性：用 DSH 的 schedule 服务给自己排「内省时刻」

- `ctx.get('schedule')` → `schedule.create/edit/delete`：跨轮唤醒，不靠用户消息。
- 限流：`initiativeEveryMs`（默认 0=关闭；开启后最小 30 分钟）；代码里有同标题去重与
  并发闸（`initiativeInFlight`），防止一次重载建出多个任务。
- 说什么是模型决定，什么时候说是需求决定的（内核 L2 目标 + drive 冷却）。

## 6. 身体：DSH 工具就是她的效应器

`sidecar/laap_body.py` 把 DSH 工具登记成 11 个能力（L0–L3 风险分级）：
`conversation.reply`、`memory.*`、`state.inspect`、`world.query`、`schedule.manage`、
`file.read/write`、`shell.exec`（L3 不可逆）、`notify.send`。工具回显经
`capability_for_tool` 映射成本体感/痛觉；失败走 `recovery_plan`（retry/replan/confirm）。

## 7. 与 dsh-go 原生插件的关系

两套东西不要混：
- **本插件是 Cordis Host 插件**（Harness 侧），走 profile + bundle patch + `inject`；
  安装/启用用 DSH 的插件管理器（plugin_manager / `dsh plugin --profile <name> add`）。
- **dsh-go 手机原生插件** 是另一套：目录在 `$DSH_HOME/dsh-go/plugins/`，用 `dsh plugin add` 装，
  影响的是手机 App 的原生界面（胶囊/菜单/面板）。
本仓库只做 Host 插件；如果以后要手机原生 UI，是另写一个 dsh-go 插件去读 laap_state。

## 8. 配置与状态目录

- 配置：`cordis.patch.yml` 的 `config` 块（可被 profile 覆盖）。
- 状态：`stateDir`（默认 `~/.laap`）——`lifeform.json`、`kernel/`、`cultivation/`、`body/`、
  `memory.vault`。运行时状态不进仓库。

## 9. 为什么这样分层

DSH 提供：模型调用、工具、审批、会话事件、日程、生命周期。
LAAP 提供：身份、需求、内驱、记忆、身体图式、认知内核。
两边通过一个 JSONL sidecar 协议桥接——DSH 重启时 sidecar 可独立存活，内核状态不丢；
模型（N/S）可以换，主体状态（G/C）不换。
