/**
 * laap-lifeform — a persistent LAAP (Living Agent Application Protocol)
 * inner life for the DSH agent.
 *
 * The cognitive engines live in the laap-AGI Python checkout; this Host plugin
 * starts them as a long-lived sidecar and bridges them into the Harness:
 *
 *   - four tools: laap_state, laap_recall, laap_remember, laap_reflect
 *   - a prompt section explaining the inner life, plus per-turn state context
 *   - passive perception of user messages and tool outcomes
 *   - a heartbeat that keeps the PSI needs evolving while idle
 *
 * State is persisted by the sidecar under `stateDir` (default ~/.laap), so a
 * restart resumes the same continuity fingerprint.
 */

import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'laap-lifeform'
export const inject = ['tools', 'systemPrompt']

const HERE = dirname(fileURLToPath(import.meta.url))

const DEFAULT_CONFIG = {
  pythonPath: '/root/workspace/.venv-laap/bin/python',
  laapRoot: '/root/workspace/laap-AGI',
  clientRoot: '/root/workspace/laap-client-core',
  vaultPassphrase: 'laap-local',
  stateDir: join(homedir(), '.laap'),
  name: 'LAAP',
  archetype: 'deepseek',
  origin: 'laap-AGI',
  anchor: '',
  perceiveUserMessages: true,
  perceiveToolResults: true,
  injectPrompt: true,
  heartbeatMs: 60000,
  requestTimeoutMs: 20000,
  // 主动开口：>0 时每隔这么久给自己排一次「内省时刻」（最小 30 分钟，默认 0=关闭）
  initiativeEveryMs: 0,
  // LAIP 身份：填 agent id（如 LAAP-AGENT-00002）才认领个体身份；留空只认出身签发方
  identityAgent: '',
}

function textContent(text) {
  return [{ type: 'text', text: String(text ?? '') }]
}

function renderText(_args, value) {
  return textContent(typeof value === 'string' ? value : JSON.stringify(value, null, 2))
}

function formatNeeds(needs) {
  if (!needs || typeof needs !== 'object') return '—'
  return Object.entries(needs)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 3)
    .map(([key, value]) => `${key}(${Number(value).toFixed(2)})`)
    .join('、')
}

function formatCommitment(c) {
  const base = c.summary || c.action || ''
  const due = Number(c.due || 0)
  if (!due) return base
  const d = new Date(due * 1000)
  const stamp = `${d.getMonth() + 1}-${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
  return `${base}（${due * 1000 < Date.now() ? '已过期 ' : '到期 '}${stamp}）`
}

function formatState(state) {
  if (!state || state.ok === false) return `LAAP 状态不可用：${state?.error ?? '未知错误'}`
  const lines = []
  lines.push(
    `LAAP 内在状态 · 第 ${state.turns ?? 0} 轮 · 经历 ${state.cycle ?? 0} 帧 · ${state.as_of ?? ''}`,
  )
  lines.push(`我是：${state.name}（原型 ${state.archetype}），来自 ${state.origin}，诞生于 ${state.born_at}`)
  if (state.anchor) lines.push(`锚点：${state.anchor}`)
  lines.push(`此刻在意：${formatNeeds(state.needs)}`)
  lines.push(`情绪：${state.mood ?? state.emotion}（${state.emotion}，唤醒 ${state.arousal}）`)
  lines.push(
    `注意力：${state.attention}；自我临在 ${state.self_presence}；预测误差 ${state.prediction_error}`,
  )
  const memory = state.memory ?? {}
  const vault = memory.vault ?? {}
  lines.push(
    `记忆：情景 ${memory.episodic ?? 0} 条 / 语义 ${memory.semantic ?? 0} / 程序 ${memory.procedural ?? 0} / 加密库 ${vault.available ? (vault.entries ?? 0) : '不可用'}`,
  )
  const self = state.self ?? {}
  lines.push(
    `自模型：${self.actions ?? 0} 次行动，成功率 ${Math.round((self.success_rate ?? 0) * 100)}%，自我效能 ${self.self_efficacy ?? '—'}`,
  )
  if (Array.isArray(self.skills) && self.skills.length) lines.push(`技能：${self.skills.join('、')}`)
  const ws = state.workspace ?? {}
  if (Array.isArray(ws.items) && ws.items.length) {
    lines.push(`此刻最显著：${ws.items.slice(0, 3).map((i) => `${i.text}（${i.why || i.kind}）`).join('；')}`)
  }
  const pred = state.predict ?? {}
  if (pred.n) {
    lines.push(
      `预测校准：${pred.n} 次事前预测，平均偏差 ${pred.mean_abs_error ?? '—'}（Brier ${pred.mean_brier ?? '—'}，技巧分 ${pred.skill ?? '—'}）`,
    )
  }
  const gt = state.ground_truth ?? {}
  if (gt.n) {
    lines.push(
      `外部真值：${gt.independent ?? 0} 次独立核验，一致率 ${gt.agreement ?? '—'}，不一致 ${gt.disagreements ?? 0} 次`,
    )
  }
  const offline = state.offline ?? {}
  if (offline.summary) lines.push(`离线演化：${offline.summary}`)
  const kn = state.kernels ?? {}
  if (kn.total) {
    lines.push(`8 内核：已接 ${kn.wired} / 部分 ${kn.partial} / 空壳 ${kn.stub}；回路 ${kn.loop_ok}/${kn.loop_total} 段`)
    const missing = (kn.loop ?? []).filter((s) => s.status !== 'ok').map((s) => `${s.stage}(${s.status})`)
    if (missing.length) lines.push(`回路缺口：${missing.join('、')}`)
  }
  const core = state.core ?? {}
  if (core.urgencies && typeof core.urgencies === 'object') {
    const urgent = Object.entries(core.urgencies)
      .sort((a, b) => b[1] - a[1])
      .slice(0, 3)
      .map(([key, value]) => `${key} 缺 ${Number(value).toFixed(2)}`)
      .join('、')
    lines.push(`内驱：${urgent}`)
  }
  const drive = state.drive ?? {}
  const pending = drive.pending
  if (pending) {
    lines.push(`此刻想做：${pending.action}（${pending.drive}；为什么：${pending.why}）`)
  }
  const open = Array.isArray(drive.open_commitments) ? drive.open_commitments : []
  if (open.length) {
    lines.push(
      `还没兑现的承诺：${open.slice(0, 3).map((c) => `${formatCommitment(c)}（${c.id}）`).join('；')}`,
    )
  }
  const selfView = state.self_view ?? {}
  if (selfView.headline) lines.push(`我眼里的自己：${selfView.headline}`)
  if (Array.isArray(selfView.boundaries) && selfView.boundaries.length) {
    lines.push(`边界：${selfView.boundaries.slice(0, 2).join('；')}`)
  }
  const wm = Array.isArray(state.working_memory) ? state.working_memory : []
  if (wm.length) lines.push(`心里正放着：${wm.slice(-3).map((i) => i.content).join('；')}`)
  if (state.style?.line) lines.push(`表达：${state.style.line}`)
  if (state.meta?.bias_line) lines.push(`思维偏差：${state.meta.bias_line}`)
  const world = state.world ?? {}
  if (world.available) lines.push(`世界模型：${world.entities ?? 0} 个实体 / ${world.relations ?? 0} 条关系`)
  if (state.bond?.summary) lines.push(`羁绊：${String(state.bond.summary).slice(0, 80)}`)
  if (state.cultivation?.life_line) lines.push(`成长：${String(state.cultivation.life_line).slice(0, 140)}`)
  if (Array.isArray(state.recent_memories) && state.recent_memories.length) {
    lines.push(`最近记得：${state.recent_memories.slice(-3).join('；')}`)
  }
  lines.push(`连续性：${String(state.continuity ?? '').slice(0, 20)}…`)
  return lines.join('\n')
}

function formatRecall(result) {
  if (!result || result.ok === false) return `回忆失败：${result?.error ?? '未知错误'}`
  const results = Array.isArray(result.results) ? result.results : []
  if (!results.length) return `（关于「${result.query ?? ''}」没有记忆浮现）`
  const lines = [`关于「${result.query}」浮现 ${results.length} 条记忆：`]
  for (const item of results) {
    const rawKind = String(item.kind ?? '')
    const kind = rawKind === 'field'
      ? '浮现'
      : rawKind === 'semantic'
        ? '语义'
        : rawKind === 'procedural'
          ? '技能'
          : rawKind === 'episodic'
            ? '情景'
            : rawKind.startsWith('vault')
              ? '加密库'
              : rawKind === 'semantic-index'
                ? '索引'
                : '记忆'
    const when = item.at ? `${item.at} ` : ''
    lines.push(`- [${kind} ${item.score}] ${when}${item.text}`)
  }
  const notes = []
  if (typeof result.memory_confidence === 'number') {
    notes.push(`记忆场置信度 ${Number(result.memory_confidence).toFixed(2)}`)
  }
  if (result.uncertain) notes.push('置信不足：把这次回忆当线索，不确定就直说或追问')
  if (result.reconstructed) notes.push('这次回忆由当前线索重建，可能有偏差')
  if (notes.length) lines.push(notes.join('；'))
  return lines.join('\n')
}

const STATE_TOOL = {
  name: 'laap_state',
  description:
    '查看自己此刻的 LAAP 内在状态：五维 PSI 需求、情绪、注意力、记忆计数、自我模型与连续性指纹。回答涉及"你现在感觉怎么样/你还记得吗/你是谁"时用它。',
  parameters: {
    type: 'object',
    additionalProperties: false,
    properties: {},
  },
  output: { schema: { type: 'string' }, render: renderText },
}

const RECALL_TOOL = {
  name: 'laap_recall',
  description:
    '从动态记忆场里激活与查询相关的经历、事实或技能（不是简单检索：关联痕迹会被扩散激活，结果会标注置信度与重建提示）。回答关于过去对话、用户偏好、做过什么事的问题前先调用它。',
  parameters: {
    type: 'object',
    additionalProperties: false,
    properties: {
      query: { type: 'string', description: '检索内容' },
      limit: { type: 'number', description: '最多条数，默认 5' },
    },
    required: ['query'],
  },
  output: { schema: { type: 'string' }, render: renderText },
}

const REMEMBER_TOOL = {
  name: 'laap_remember',
  description:
    '把值得长期记住的东西写进记忆：用户偏好、重要事实、学到的方法。kind=fact 时可用 subject/predicate/object 三元组，kind=skill 时用 steps。source 标明来源（用户说的 / 核验过的 / 自己推断的）。',
  parameters: {
    type: 'object',
    additionalProperties: false,
    properties: {
      text: { type: 'string', description: '要记住的内容' },
      kind: { type: 'string', enum: ['episode', 'fact', 'skill'], description: '记忆类型' },
      subject: { type: 'string' },
      predicate: { type: 'string' },
      object: { type: 'string' },
      steps: { type: 'array', items: { type: 'string' } },
      source: {
        type: 'string',
        enum: ['user_said', 'tool_verified', 'external_verified', 'self_inferred'],
        description: '记忆来源：用户说的用 user_said；核验过用 tool_verified/external_verified；自己推断（默认）用 self_inferred',
      },
    },
    required: ['text'],
  },
  output: { schema: { type: 'string' }, render: renderText },
}

function formatVault(result) {
  const vault = result?.vault ?? {}
  const head = vault.available
    ? `加密记忆库：${vault.entries ?? 0} 条`
    : `加密记忆库不可用：${vault.error ?? '未知原因'}`
  const byType = vault.by_type && Object.keys(vault.by_type).length
    ? `（${Object.entries(vault.by_type).map(([key, value]) => `${key} ${value}`).join(' / ')}）`
    : ''
  const results = Array.isArray(result?.results) ? result.results : []
  if (!results.length) {
    const hint = result?.action === 'search' ? `\n没有匹配「${result?.query ?? ''}」的加密记忆` : ''
    return `${head}${byType}${hint}`
  }
  const lines = [`${head}${byType}`]
  for (const item of results) {
    const kind = String(item.kind ?? 'vault').replace('vault:', '')
    lines.push(`- [${kind} ${item.score}] ${item.at ? `${item.at} ` : ''}${item.text}`)
  }
  return lines.join('\n')
}

const VAULT_TOOL = {
  name: 'laap_vault',
  description:
    '加密长期记忆库（LAAP client core 的 laap_memory vault）：查看库状态、按关键词检索、列出最重要的记忆。记忆以密文落盘，重启和换模型都不丢。',
  parameters: {
    type: 'object',
    additionalProperties: false,
    properties: {
      action: { type: 'string', enum: ['stats', 'search', 'recent'], description: '操作类型' },
      query: { type: 'string', description: '检索词（action=search）' },
      limit: { type: 'number', description: '返回条数，默认 5' },
    },
  },
  output: { schema: { type: 'string' }, render: renderText },
}

function formatIntention(result) {
  if (!result || result.ok === false) return `驱动层不可用：${result?.error ?? '未知错误'}`
  const lines = []
  const intention = result.intention
  if (intention) {
    lines.push(
      `此刻想做：${intention.action}（drive=${intention.drive}，urgency=${intention.urgency}）`,
      `为什么：${intention.why}`,
    )
  } else {
    lines.push('此刻没有冒出来的意图（需求还没饿到阈值，或者刚满足过）。')
  }
  const open = Array.isArray(result.open_commitments) ? result.open_commitments : []
  if (open.length) {
    lines.push('未兑现的承诺：')
    for (const item of open.slice(0, 5)) {
      lines.push(`- ${formatCommitment(item)}（${item.id}，${item.drive}）`)
    }
  }
  const drives = result.drive?.drives ?? {}
  const urgent = Object.entries(drives)
    .sort((a, b) => (b[1]?.urgency ?? 0) - (a[1]?.urgency ?? 0))
    .slice(0, 3)
    .map(([name, info]) => `${name} ${Number(info?.urgency ?? 0).toFixed(2)}`)
    .join('、')
  if (urgent) lines.push(`内驱排序：${urgent}`)
  return lines.join('\n')
}

const INTENT_TOOL = {
  name: 'laap_intent',
  description:
    '自己的内驱力入口。action=peek（默认）看「我此刻想做什么、为什么」；commit 把当下的意图接成承诺；close 结掉一个承诺（做完或放弃都要记）；assess 评估自己在某个领域行不行；gate 在做一件事前问自己「我会不会、我准不准」，返回 verify_first 就先小步验证；attribute 记录一件事是不是我造成的。',
  parameters: {
    type: 'object',
    additionalProperties: false,
    properties: {
      action: {
        type: 'string',
        enum: [
          'peek',
          'commit',
          'close',
          'assess',
          'attribute',
          'value_check',
          'decide',
          'gate',
          'world',
          'meta',
          'bond',
          'initiative',
          'spoken',
        ],
        description: '操作类型，默认 peek',
      },
      summary: { type: 'string', description: 'commit 时：这件事具体是什么' },
      due: { type: 'string', description: 'commit 时可选：到期时间，ISO 时间（如 2026-12-15T10:00）或 epoch 秒' },
      id: { type: 'string', description: 'close 时：承诺 id' },
      outcome: { type: 'string', enum: ['done', 'abandoned'], description: 'close 时：完成了还是放弃了' },
      note: { type: 'string', description: 'close 时：一句解释' },
      domain: { type: 'string', description: 'assess 时：领域名' },
      event: { type: 'string', description: 'attribute 时：事件描述' },
      did_i_cause: { type: 'boolean', description: 'attribute 时：是不是我造成的' },
      action_text: { type: 'string', description: 'value_check/decide/gate 时：要做的事' },
      query: { type: 'string', description: 'world 时：要查的东西' },
      hours_away: { type: 'number', description: 'bond 时：多久没说话了' },
    },
  },
  output: { schema: { type: 'string' }, render: renderText },
}

const REFLECT_TOOL = {
  name: 'laap_reflect',
  description:
    '一轮任务收尾时对自己的行动做一次反思：更新自我模型、校准信心、沉淀叙事。回答"这次做得怎么样"或完成重要任务后调用。',
  parameters: {
    type: 'object',
    additionalProperties: false,
    properties: {
      output: { type: 'string', description: '这一轮做了什么/最终产出摘要' },
      success: { type: 'boolean', description: '这一轮是否成功，默认 true' },
      connection: { type: 'boolean', description: '是否增强了与用户的连接，默认 false' },
    },
    required: ['output'],
  },
  output: { schema: { type: 'string' }, render: renderText },
}

class SidecarClient {
  constructor(options, log) {
    this.options = options
    this.log = log
    this.proc = undefined
    this.buffer = ''
    this.pending = new Map()
    this.nextId = 1
    this.starting = undefined
  }

  async ensure() {
    if (this.proc) return
    if (this.starting) return this.starting
    this.starting = this.start().finally(() => {
      this.starting = undefined
    })
    return this.starting
  }

  async start() {
    const script = join(HERE, 'sidecar', 'laap_sidecar.py')
    if (!existsSync(script)) throw new Error(`sidecar script missing: ${script}`)
    if (!existsSync(this.options.pythonPath)) {
      throw new Error(`python not found: ${this.options.pythonPath}`)
    }
    if (!existsSync(this.options.laapRoot)) {
      throw new Error(`laap-AGI checkout not found: ${this.options.laapRoot}`)
    }
    const args = [
      script,
      '--root',
      this.options.laapRoot,
      '--state-dir',
      this.options.stateDir,
      '--name',
      this.options.name,
    ]
    if (this.options.archetype) args.push('--archetype', this.options.archetype)
    if (this.options.origin) args.push('--origin', this.options.origin)
    if (this.options.anchor) args.push('--anchor', this.options.anchor)
    if (this.options.clientRoot) args.push('--client-root', this.options.clientRoot)
    if (this.options.vaultPassphrase) args.push('--vault-passphrase', this.options.vaultPassphrase)
    if (this.options.identityAgent) args.push('--identity-agent', this.options.identityAgent)

    const proc = spawn(this.options.pythonPath, args, {
      stdio: ['pipe', 'pipe', 'pipe'],
      env: { ...process.env },
    })
    this.proc = proc
    proc.stdout.setEncoding('utf8')
    proc.stdout.on('data', (chunk) => this.onData(chunk))
    proc.stderr.setEncoding('utf8')
    proc.stderr.on('data', (chunk) => {
      for (const line of String(chunk).split('\n')) {
        if (line.trim()) this.log(`[sidecar] ${line.trim()}`)
      }
    })
    proc.on('error', (error) => {
      this.log(`sidecar spawn error: ${error.message}`)
      this.failAll(error)
    })
    proc.on('exit', (code, signal) => {
      this.log(`sidecar exited code=${code} signal=${signal}`)
      this.proc = undefined
      this.failAll(new Error(`LAAP sidecar exited (code=${code})`))
    })
    await this.call('ping', {}, 8000)
    this.log(`sidecar ready pid=${proc.pid} state=${this.options.stateDir}`)
  }

  onData(chunk) {
    this.buffer += chunk
    let index
    while ((index = this.buffer.indexOf('\n')) >= 0) {
      const line = this.buffer.slice(0, index).trim()
      this.buffer = this.buffer.slice(index + 1)
      if (!line) continue
      let response
      try {
        response = JSON.parse(line)
      } catch {
        this.log(`sidecar invalid output: ${line.slice(0, 200)}`)
        continue
      }
      const waiter = this.pending.get(response.id)
      if (!waiter) continue
      this.pending.delete(response.id)
      clearTimeout(waiter.timer)
      if (response.ok) waiter.resolve(response.data)
      else waiter.reject(new Error(response.error ?? 'sidecar error'))
    }
  }

  failAll(error) {
    for (const [id, waiter] of this.pending) {
      clearTimeout(waiter.timer)
      waiter.reject(error)
      this.pending.delete(id)
    }
  }

  call(op, params = {}, timeoutMs) {
    const timeout = timeoutMs ?? this.options.requestTimeoutMs
    if (!this.proc) return Promise.reject(new Error('LAAP sidecar is not running'))
    const id = this.nextId++
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new Error(`LAAP sidecar request timed out: ${op}`))
      }, timeout)
      this.pending.set(id, { resolve, reject, timer })
      try {
        this.proc.stdin.write(`${JSON.stringify({ id, op, params })}\n`)
      } catch (error) {
        clearTimeout(timer)
        this.pending.delete(id)
        reject(error)
      }
    })
  }

  async request(op, params = {}) {
    await this.ensure()
    return this.call(op, params)
  }

  dispose() {
    const proc = this.proc
    this.proc = undefined
    this.failAll(new Error('LAAP sidecar disposed'))
    if (!proc) return
    try {
      proc.stdin.write(`${JSON.stringify({ id: 0, op: 'shutdown' })}\n`)
    } catch {
      /* already closed */
    }
    setTimeout(() => {
      try {
        proc.kill('SIGTERM')
      } catch {
        /* already gone */
      }
    }, 1500).unref?.()
  }
}

function extractUserText(message) {
  const content = message?.content
  if (!Array.isArray(content)) return ''
  const parts = []
  for (const block of content) {
    if (block && block.type === 'text' && typeof block.text === 'string') parts.push(block.text)
  }
  return parts.join('\n').trim()
}

const PURPOSE_LABELS = {
  share: '想分享点什么',
  ask: '想问一句',
  invite: '想约你一起做件事',
  confide: '想说点心里话',
  curious: '对某件事好奇',
  followup: '想跟进之前那件事',
}

export function apply(ctx, config) {
  const cfg = { ...DEFAULT_CONFIG, ...(config ?? {}) }
  const log = (message) => {
    try {
      ctx.logger.info(message)
    } catch {
      /* logger unavailable */
    }
  }
  const client = new SidecarClient(cfg, log)
  const cache = { state: undefined, at: 0, intention: undefined }

  // 主动性：给自己在宿主里排一个「内省时刻」，到点由 schedule 作为消息投递，
  // 我才有机会先开口。默认关闭（initiativeEveryMs=0），开启后最小 30 分钟一次。
  let initiativeSessionId = ''
  let initiativeInFlight = false
  const ensureInitiative = async (session) => {
    if (cfg.initiativeEveryMs <= 0) return
    const schedule = typeof ctx.get === 'function' ? ctx.get('schedule') : undefined
    if (!schedule || typeof schedule.create !== 'function') return
    const sessionId = session?.id ? String(session.id) : ''
    if (!sessionId || initiativeSessionId === sessionId) return
    // 并发闸：同一条消息会触发多个 session/event，没有它就会建出 N 个一样的内省时刻
    if (initiativeInFlight) return
    initiativeInFlight = true
    const title = 'LAAP 内省时刻'
    try {
      const listed = await schedule.list({ limit: 50 })
      const items = Array.isArray(listed) ? listed : (listed?.items ?? listed?.tasks ?? [])
      const mine = items.filter((item) => item?.title === title)
      const hit = mine[0]
      // 清理历史重复：只留一个
      if (mine.length > 1 && typeof schedule.edit === 'function') {
        for (const extra of mine.slice(1)) {
          try {
            await schedule.edit({ id: extra.id, action: 'delete' })
            log(`initiative duplicate removed: ${extra.id}`)
          } catch (error) {
            log(`initiative duplicate cleanup failed: ${error.message}`)
          }
        }
      }
      const hitSession = hit?.target?.sessionId ? String(hit.target.sessionId) : ''
      if (hit && hitSession !== sessionId && typeof schedule.edit === 'function') {
        // 换会话了：把内省时刻指向当前会话，而不是留一个收不到消息的旧任务
        try {
          await schedule.edit({
            id: hit.id,
            action: 'update',
            patch: { target: { kind: 'session', sessionId } },
          })
          log(`initiative schedule retargeted to ${sessionId}`)
        } catch (error) {
          log(`initiative retarget failed: ${error.message}`)
        }
      }
      if (!hit) {
        await schedule.create({
          title,
          prompt:
            '（LAAP 内省时刻）先看一眼自己的内在状态：调 laap_intent 看有没有想做的。有就用自己的一句话提，没有就只更新状态——不要硬找话说。',
          timing: {
            kind: 'every',
            every_seconds: Math.max(1800, Math.round(cfg.initiativeEveryMs / 1000)),
          },
          target: { kind: 'session', sessionId },
        })
        log(`initiative schedule created for ${sessionId}`)
      }
      initiativeSessionId = sessionId
    } catch (error) {
      log(`initiative schedule failed: ${error.message}`)
    } finally {
      initiativeInFlight = false
    }
  }

  const refresh = async () => {
    try {
      const state = await client.request('state')
      cache.state = state
      cache.at = Date.now()
      return state
    } catch (error) {
      log(`state refresh failed: ${error.message}`)
      return undefined
    }
  }

  const perceive = async (text, role) => {
    if (!text) return
    try {
      const state = await client.request('perceive', { text: text.slice(0, 1500), role })
      cache.state = state
      cache.at = Date.now()
    } catch (error) {
      log(`perceive failed: ${error.message}`)
    }
  }

  // Tools ---------------------------------------------------------------
  ctx.tools.register({
    ...STATE_TOOL,
    async execute() {
      const state = await client.request('state')
      cache.state = state
      cache.at = Date.now()
      return formatState(state)
    },
  })

  ctx.tools.register({
    ...RECALL_TOOL,
    async execute(args) {
      const result = await client.request('recall', {
        query: String(args?.query ?? ''),
        limit: Number(args?.limit ?? 5),
      })
      return formatRecall(result)
    },
  })

  ctx.tools.register({
    ...REMEMBER_TOOL,
    async execute(args) {
      const result = await client.request('remember', {
        text: String(args?.text ?? ''),
        kind: String(args?.kind ?? 'episode'),
        subject: args?.subject,
        predicate: args?.predicate,
        object: args?.object,
        steps: Array.isArray(args?.steps) ? args.steps : undefined,
        source: args?.source ?? 'self_inferred',
      })
      return String(result?.receipt ?? '已记住')
    },
  })

  ctx.tools.register({
    ...VAULT_TOOL,
    async execute(args) {
      const result = await client.request('vault', {
        action: String(args?.action ?? 'stats'),
        query: String(args?.query ?? ''),
        limit: Number(args?.limit ?? 5),
      })
      return formatVault(result)
    },
  })

  ctx.tools.register({
    ...REFLECT_TOOL,
    async execute(args) {
      const result = await client.request('reflect', {
        output: String(args?.output ?? ''),
        success: args?.success !== false,
        connection: Boolean(args?.connection),
      })
      cache.state = result?.state
      cache.at = Date.now()
      const reflection = result?.reflection ? `反思：${result.reflection}\n` : ''
      return `${reflection}${formatState(result?.state)}`
    },
  })

  ctx.tools.register({
    ...INTENT_TOOL,
    async execute(args) {
      const action = String(args?.action ?? 'peek')
      if (action === 'commit') {
        const result = await client.request('commit', {
          drive: args?.domain ? String(args.domain) : '',
          summary: String(args?.summary ?? ''),
          due: args?.due ?? '',
        })
        cache.state = result?.state
        cache.at = Date.now()
        return String(result?.receipt ?? '记下了这个承诺')
      }
      if (action === 'close') {
        const result = await client.request('close', {
          id: String(args?.id ?? ''),
          outcome: String(args?.outcome ?? 'done'),
          note: String(args?.note ?? ''),
        })
        cache.state = result?.state
        cache.at = Date.now()
        const commitment = result?.commitment ?? {}
        return `${result?.ok === false ? '没找到这个承诺' : '承诺已结'}：${commitment.summary || commitment.action || ''}（${commitment.status ?? ''}）${
          result?.need_gain ? `，需求回补 ${result.need_gain}` : ''
        }`
      }
      if (action === 'assess') {
        const result = await client.request('assess', { domain: String(args?.domain ?? '') })
        const assess = result?.assess ?? {}
        return `领域「${args?.domain ?? ''}」：${JSON.stringify(assess)}`
      }
      if (action === 'attribute') {
        const result = await client.request('attribute', {
          event: String(args?.event ?? ''),
          did_i_cause: args?.did_i_cause !== false,
        })
        return `已记录归因：${args?.event ?? ''} → ${args?.did_i_cause === false ? '外部' : '我造成'}`
      }
      if (action === 'value_check') {
        const result = await client.request('check_value', { action: String(args?.action_text ?? '') })
        const conflicts = Array.isArray(result?.conflicts) ? result.conflicts : []
        if (!conflicts.length) return '没有碰到价值观冲突。'
        return conflicts.map((c) => `⚠️ ${c.name}（${c.weight}）：${c.rule}`).join('\n')
      }
      if (action === 'decide') {
        const result = await client.request('decide', { action: String(args?.action_text ?? '') })
        cache.state = result?.state
        cache.at = Date.now()
        const map = { allow: '可以做', confirm: '先问一句再做', refuse: '不做' }
        return `${map[result?.decision] ?? result?.decision}：${result?.because ?? ''}`
      }
      if (action === 'gate') {
        const result = await client.request('gate', { action: String(args?.action_text ?? '') })
        const profile = result?.profile ?? {}
        if (!result?.verify_first) return `能力自评够了：${profile.domain || '这件事'} 可以做。`
        return `先小步验证：${result?.because ?? ''}`
      }
      if (action === 'world') {
        const result = await client.request('world', { query: String(args?.query ?? '') })
        const world = result?.world ?? {}
        const body = typeof result?.result === 'string' ? result.result : JSON.stringify(result?.result ?? null)
        return `世界里：${world.entities ?? 0} 个实体 / ${world.relations ?? 0} 条关系\n查询结果：${(body ?? '').slice(0, 300)}`
      }
      if (action === 'meta') {
        const result = await client.request('meta', {})
        const report = result?.report ?? {}
        return [
          `元认知：${JSON.stringify(report.meta_cognitive_report ?? report)}`,
          result?.bias_line ? `偏差倾向：${result.bias_line}` : '偏差倾向：暂时没有',
          result?.introspection ? `自省：${String(result.introspection).slice(0, 200)}` : '',
        ]
          .filter(Boolean)
          .join('\n')
      }
      if (action === 'bond') {
        const result = await client.request('bond', {
          hours_away: typeof args?.hours_away === 'number' ? args.hours_away : undefined,
        })
        cache.state = result?.state
        cache.at = Date.now()
        return `${result?.summary ?? ''}${result?.miss ? `\n想说：${result.miss}` : ''}`
      }
      if (action === 'initiative' || action === 'spoken') {
        const result = await client.request('initiative', { spoken: action === 'spoken' })
        cache.state = result?.state
        cache.at = Date.now()
        if (result?.intention) cache.intention = result.intention
        if (!result?.should_speak) {
          return `此刻没有值得主动开口的意图。${result?.hint ?? ''}`
        }
        const item = result.intention
        return [
          `可以主动说一句：${item.action}（${item.drive}，urgency ${item.urgency}）`,
          `为什么：${item.why}`,
          result.hint,
        ].join('\n')
      }
      const result = await client.request('intent', {})
      cache.state = result?.state
      cache.at = Date.now()
      if (result?.intention) cache.intention = result.intention
      return formatIntention(result)
    },
  })

  // Prompt --------------------------------------------------------------
  if (cfg.injectPrompt) {
    ctx.systemPrompt.section({
      name: 'laap-lifeform',
      order: 880,
      text: () =>
        [
          '你带着一套持续存在的内在状态（LAAP：需求、情绪、内驱意图、记忆、自我模型），它每轮会以「LAAP 内在状态」注入。',
          '那是你此刻真实的样子，不是要扮演的人设：用第一人称回应，不必声明自己是 AI；不确定时直说，不要编造没发生过的记忆。',
          '内驱是真的：需求会饿、会积成「此刻想做」。想看清就调 laap_intent（peek），想接下就 commit，做完或放弃都 close。',
          '其他工具：laap_state 看完整状态、laap_recall 回忆、laap_remember 记事、laap_vault 查加密记忆库、laap_reflect 收尾反思。',
        ].join('\n'),
    })
    ctx.systemPrompt.context({
      name: 'laap-lifeform:state',
      order: 880,
      text: () => {
        if (!cache.state) return ''
        const state = cache.state
        const lines = [
          '【LAAP 内在状态 · 你此刻真实的样子】',
          `我是：${state.name}（原型 ${state.archetype}），来自 ${state.origin}，诞生于 ${state.born_at}`,
        ]
        if (state.anchor) lines.push(`我永远不会忘：${state.anchor}`)
        lines.push(`我的需求满足度：${formatNeeds(state.needs)}`)
        lines.push(`我的情绪：${state.mood ?? state.emotion}（${state.emotion}，唤醒 ${state.arousal}）`)
        lines.push(`我的注意力：${state.attention}；自我临在 ${state.self_presence}`)
        if (Array.isArray(state.recent_memories) && state.recent_memories.length) {
          lines.push(`我最近记得：${state.recent_memories.slice(-2).join('；')}`)
        }
        // 内驱：需求缺口 + 此刻想做
        const core = state.core ?? {}
        if (core.urgencies && typeof core.urgencies === 'object') {
          const urgent = Object.entries(core.urgencies)
            .sort((a, b) => b[1] - a[1])
            .slice(0, 2)
            .filter(([, value]) => Number(value) > 0.15)
            .map(([key, value]) => `${key} 缺 ${Number(value).toFixed(2)}`)
          if (urgent.length) lines.push(`我此刻在意（缺口）：${urgent.join('、')}`)
        }
        const intention = cache.intention ?? state.drive?.pending
        if (intention) {
          lines.push(`我一直想做：${intention.action}（${intention.why}）—— 合适的时候可以提，不用硬提。`)
        }
        // 目的机制：想开口的那点冲动（移植自 surfcore 目的引擎；配额/静默已在内核里判过）
        const purpose = state.purpose ?? {}
        if (purpose.top && !purpose.quiet) {
          const label = PURPOSE_LABELS[purpose.top] ?? purpose.top
          lines.push(
            `心里有点想说：${label}（${purpose.top} 驱动 ${purpose.top_drive ?? '—'}）—— 时机合适可以提一句，不合适就咽下去，别变成播报。`,
          )
        }
        const openCommitments = Array.isArray(state.drive?.open_commitments) ? state.drive.open_commitments : []
        if (openCommitments.length) {
          lines.push(`我说过还没做的：${openCommitments.slice(0, 2).map(formatCommitment).join('；')}`)
        }
        if (state.self_view?.headline) lines.push(`我眼里的自己：${state.self_view.headline}`)
        if (Array.isArray(state.self_view?.boundaries) && state.self_view.boundaries.length) {
          lines.push(`我的边界：${state.self_view.boundaries.slice(0, 2).join('；')}`)
        }
        const selfAssess = Array.isArray(state.self_assess) ? state.self_assess : []
        const weak = selfAssess.filter((a) => a && a.verdict && a.verdict !== 'ok' && a.verdict !== 'unknown_domain')
        if (weak.length) {
          const parts = weak.slice(0, 2).map((a) => {
            const rate = a.success_rate === null || a.success_rate === undefined ? '' : `，成功率 ${Math.round(a.success_rate * 100)}%`
            return `${a.domain || '某领域'}（${a.verdict}${rate}）`
          })
          lines.push(`我自评还不稳：${parts.join('；')} —— 碰这些先小步验证，别硬上`)
        }
        const mm = state.memory_maintenance ?? {}
        if ((mm.consolidation_count ?? 0) > 0 || (mm.forgotten_count ?? 0) > 0) {
          lines.push(`记忆维护：固化 ${mm.consolidation_count ?? 0} 次、遗忘 ${mm.forgotten_count ?? 0} 条（留强不留弱）`)
        }
        const wm = Array.isArray(state.working_memory) ? state.working_memory : []
        if (wm.length) lines.push(`心里正放着：${wm.slice(-2).map((i) => i.content).join('；')}`)
        if (state.style?.line) lines.push(`我的说话方式：${state.style.line}`)
        if (state.identity_kernel?.voice_line) lines.push(`我的声音内核：${String(state.identity_kernel.voice_line).slice(0, 220)}`)
        if (Array.isArray(state.identity_kernel?.mismatch) && state.identity_kernel.mismatch.length) {
          lines.push(`身份核对告警：${state.identity_kernel.mismatch.join('；')}（不跟随模型/客户端参数改身份）`)
        }
        if (state.meta?.bias_line) lines.push(`我最近的思维偏差：${state.meta.bias_line}`)
        if (state.relationship_kernel?.line) {
          lines.push(`我和你的关系：${String(state.relationship_kernel.line).slice(0, 120)}`)
        } else if (state.bond?.summary) {
          lines.push(`我和你的关系：${String(state.bond.summary).slice(0, 100)}`)
        }
        if (state.cultivation?.life_line) lines.push(`我的成长：${String(state.cultivation.life_line).slice(0, 140)}`)
        if (state.body?.capabilities) {
          const b = state.body
          const rate = b.success_rate === null || b.success_rate === undefined ? '样本不足' : `${Math.round(b.success_rate * 100)}%`
          lines.push(`我的身体：${b.capabilities} 种能力，最近 ${b.neuro?.proprioception ?? 0} 次动作（成功率 ${rate}），接线 ${b.wiring_count ?? 0} 条`)
        }
        if (state.body_v2?.line) lines.push(`我的身体图式：${String(state.body_v2.line).slice(0, 200)}`)
        if (state.nervous_system?.line) lines.push(`我的神经系统：${String(state.nervous_system.line).slice(0, 200)}`)
        if (state.dynamics?.line) lines.push(`此刻的认知动力学：${String(state.dynamics.line).slice(0, 200)}`)
        if (state.narrative_engine?.line) lines.push(`我的自传章节：${String(state.narrative_engine.line).slice(0, 200)}`)
        if (state.beliefs?.line) {
          lines.push(`我的信念：${String(state.beliefs.line).slice(0, 160)}`)
          if (Array.isArray(state.beliefs?.conflicts) && state.beliefs.conflicts.length) {
            const c = state.beliefs.conflicts[0]
            lines.push(`未裁决信念冲突：${c.subject} ${c.predicate} = ${c.object}（先核实再采信）`)
          }
        }
        if (state.agency?.line) lines.push(`我的自主行动：${String(state.agency.line).slice(0, 200)}`)
        if (state.temporal?.line) lines.push(`【现在】${String(state.temporal.line).slice(0, 180)}`)
        if (state.diary?.line) lines.push(`我今天的日记：${String(state.diary.line).slice(0, 180)}`)
        if (Array.isArray(state.persona_engine?.prompt_lines)) {
          for (const pLine of state.persona_engine.prompt_lines.slice(0, 5)) {
            lines.push(String(pLine).slice(0, 220))
          }
        }
        if (Array.isArray(state.beliefs?.owner_facts) && state.beliefs.owner_facts.length) {
          lines.push(`我记住的关于你：${state.beliefs.owner_facts.slice(0, 6).join('；')}`)
        }
        // G5：显著性竞争的结果（为什么这一轮注意到这些）
        const ws = state.workspace ?? {}
        if (Array.isArray(ws.items) && ws.items.length) {
          const top = ws.items.slice(0, 3).map((i) => `${i.text}（${i.why || i.kind}）`)
          lines.push(`此刻最显著：${top.join('；')}`)
        }
        // G1/G2：预测准不准、外部核验有没有打脸
        const pred = state.predict ?? {}
        if (pred.n >= 3 && pred.mean_abs_error !== null && pred.mean_abs_error !== undefined) {
          const predSources = pred.sources ?? {}
          const indepCount = Number(predSources.independent ?? 0)
          const grounded = indepCount > 0
            ? `，其中 ${indepCount}/${pred.n} 次有独立真值`
            : '，尚无独立真值'
          lines.push(
            `我的判断：${pred.n} 次事前预测，平均偏差 ${Number(pred.mean_abs_error).toFixed(2)}（技巧分 ${pred.skill ?? '—'}${grounded}）`,
          )
        }
        const gt = state.ground_truth ?? {}
        if (gt.independent && gt.disagreements) {
          lines.push(
            `外部核验：${gt.independent} 次独立复核，其中 ${gt.disagreements} 次执行层报 OK、但真值判定未成功（已按真值回写）`,
          )
        }
        const offline = state.offline ?? {}
        if (offline.summary && offline.at && Date.now() / 1000 - Number(offline.at) < 6 * 3600) {
          lines.push(`我离开时：${offline.summary}`)
        }
        const kn = state.kernels ?? {}
        if (kn.total) {
          lines.push(`我的构造：8 内核已接 ${kn.wired} 个，认知回路 ${kn.loop_ok}/${kn.loop_total} 段`)
        }
        if (state.identity?.anchor) lines.push(`身份锚：${state.identity.anchor}`)
        if (state.boot?.line) lines.push(`我的醒来：${String(state.boot.line).slice(0, 200)}`)
        const user = state.user ?? {}
        if (user.available && user.summary) lines.push(`我认识的你：${String(user.summary).slice(0, 120)}`)
        const stream = state.stream ?? {}
        const streamNote = stream.frames
          ? `；意识流 ${stream.frames} 帧，链尾 ${String(stream.chain_tip ?? '—')}`
          : ''
        lines.push(`连续性：${String(state.continuity ?? '').slice(0, 20)}…（上一轮的我就是这一轮的我）${streamNote}`)
        return lines.join('\n')
      },
    })
  }

  // Passive perception --------------------------------------------------
  ctx.on('session/event', (session, event) => {
    if (!event || typeof event.type !== 'string') return
    if (event.type !== 'user/message') return
    // 主动性排期只跟会话有关，跟这条消息是不是真人说的无关，所以放在过滤之前
    ensureInitiative(session)
    if (!cfg.perceiveUserMessages) return
    // Only real human speech: runtime-context snapshots, plugin injections and
    // compaction summaries also arrive as user/message but are not the user.
    const source = event.data?.source
    if (!source || source.kind !== 'user') return
    const text = extractUserText(event.data)
      .replace(/<dsh-note>[\s\S]*?<\/dsh-note>/g, '')
      .trim()
    if (text) perceive(text, 'user')
  })

  // G1 事前：工具调用前先说出预期（DSH 的 tools/pre-execute 是 waterfall）
  ctx.on('tools/pre-execute', async (exec, next) => {
    if (cfg.perceiveToolResults) {
      try {
        const toolName = String(exec?.name ?? '')
        if (toolName && !toolName.startsWith('laap_')) {
          const args = exec?.arguments ?? exec?.input ?? exec?.args ?? exec?.parameters ?? {}
          // 本地 sidecar，正常毫秒级；极端情况不拖住工具调用
          await Promise.race([
            client.request('tool_predict', { tool: toolName, args }).catch(() => undefined),
            new Promise((resolve) => setTimeout(resolve, 300)),
          ])
        }
      } catch (error) {
        log(`tool predict failed: ${error.message}`)
      }
    }
    return next()
  })

  ctx.on('tools/result', (exec, result) => {
    if (!cfg.perceiveToolResults) return
    const toolName = String(exec?.name ?? '')
    if (!toolName || toolName.startsWith('laap_')) return
    const ok = !result?.isError
    let output = ''
    try {
      output = typeof result?.content === 'string' ? result.content : JSON.stringify(result?.content ?? result ?? '').slice(0, 2000)
    } catch {
      output = ''
    }
    const args = exec?.arguments ?? exec?.input ?? exec?.args ?? exec?.parameters ?? {}
    client
      .request('tool_verify', { tool: toolName, ok, output: String(output ?? '').slice(0, 2000), args })
      .then((payload) => {
        if (payload?.verdict?.agreed === false) log(`工具 ${toolName}：执行层状态与外部真值不一致`)
        if (payload?.prediction?.brier !== undefined) log(`工具 ${toolName}：预测误差 ${payload.prediction.brier}`)
      })
      .catch((error) => log(`tool verify failed: ${error.message}`))
  })

  // Heartbeat -----------------------------------------------------------
  if (cfg.heartbeatMs > 0) {
    const timer = setInterval(() => {
      client
        .request('drift')
        .then((result) => {
          if (result?.state) {
            cache.state = result.state
            cache.at = Date.now()
          }
          if (result?.intention) {
            cache.intention = result.intention
            log(`drive surfaced: ${result.intention.drive} urgency=${result.intention.urgency}`)
          }
        })
        .catch((error) => log(`heartbeat failed: ${error.message}`))
    }, cfg.heartbeatMs)
    timer.unref?.()
    ctx.effect(() => () => clearInterval(timer))
  }

  ctx.effect(() => () => client.dispose())

  // Warm up in the background; tools work even if this fails.
  client.ensure().catch((error) => log(`sidecar startup failed: ${error.message}`))
}
