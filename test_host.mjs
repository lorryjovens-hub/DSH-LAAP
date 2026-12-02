// L2 harness: drive the plugin with a minimal fake Cordis context.
import { apply } from './index.js'

const tools = new Map()
const sections = []
const contexts = []
const listeners = new Map()
const disposers = []

// ── schedule mock：验证「内省时刻」创建 + 换会话重定向 ──
const scheduleCalls = { create: [], edit: [] }
const scheduleStore = []
const schedule = {
  list: async () => ({ items: scheduleStore, shown: scheduleStore.length, total: scheduleStore.length, limit: 50, offset: 0 }),
  create: async (request) => {
    scheduleCalls.create.push(request)
    const entry = { id: `sched-${scheduleStore.length + 1}`, title: request.title, target: request.target }
    scheduleStore.push(entry)
    return entry
  },
  edit: async (request) => {
    scheduleCalls.edit.push(request)
    const index = scheduleStore.findIndex((item) => item.id === request.id)
    if (index < 0) return { id: request.id, code: 'schedule_not_found' }
    if (request.action === 'delete') {
      const [removed] = scheduleStore.splice(index, 1)
      return { ...removed, deleted: true }
    }
    if (request.patch?.target) scheduleStore[index].target = request.patch.target
    return scheduleStore[index]
  },
}

const ctx = {
  logger: { info: (m) => console.log('[plugin]', m) },
  tools: { register: (def) => { tools.set(def.name, def); return () => tools.delete(def.name) } },
  systemPrompt: {
    section: (s) => { sections.push(s); return () => {} },
    context: (c) => { contexts.push(c); return () => {} },
  },
  on: (event, fn) => { listeners.set(event, fn); return () => {} },
  effect: (fn) => { const d = fn(); if (typeof d === 'function') disposers.push(d); return () => {} },
  get: (name) => (name === 'schedule' ? schedule : undefined),
}

apply(ctx, {
  pythonPath: '/root/workspace/.venv-laap/bin/python',
  laapRoot: '/root/workspace/laap-AGI',
  stateDir: '/tmp/laap-host-test-state',
  name: 'LAAP',
  origin: 'laap-AGI',
  heartbeatMs: 0,
  initiativeEveryMs: 6 * 3600 * 1000,
})

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))
const stateText = () => contexts[0]?.text()
const fail = (message) => { throw new Error(message) }

await sleep(4000)
console.log('registered tools:', [...tools.keys()])
for (const name of ['laap_state', 'laap_recall', 'laap_remember', 'laap_vault', 'laap_reflect', 'laap_intent']) {
  if (!tools.has(name)) fail(`missing tool: ${name}`)
}

const state = await tools.get('laap_state').execute({})
console.log('--- laap_state ---\n' + state)

const remembered = await tools.get('laap_remember').execute({
  text: '用户叫大飞鱼，喜欢语音简短回复',
  kind: 'fact',
  subject: '用户',
  predicate: '昵称',
  object: '大飞鱼',
})
console.log('--- laap_remember ---\n' + remembered)

// simulate a user message event, then check prompt context + schedule creation
listeners.get('session/event')(
  { id: 'sess-1' },
  { type: 'user/message', data: { role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: '你还记得我叫什么吗？' }] } },
)
await sleep(1500)
if (scheduleCalls.create.length !== 1) fail(`expected 1 schedule create, got ${scheduleCalls.create.length}`)
if (scheduleCalls.create[0].target?.sessionId !== 'sess-1') fail('schedule target not the live session')
if ((scheduleCalls.create[0].timing?.every_seconds ?? 0) < 1800) fail('initiative interval below the 30min floor')
console.log('--- schedule ---\n' + JSON.stringify(scheduleCalls.create[0]))

// a second session must retarget the existing task instead of stacking another one
listeners.get('session/event')(
  { id: 'sess-2' },
  { type: 'user/message', data: { role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: '换成这个会话了' }] } },
)
await sleep(800)
if (scheduleCalls.create.length !== 1) fail('second session created a duplicate schedule')
if (scheduleCalls.edit.length !== 1) fail(`expected 1 retarget edit, got ${scheduleCalls.edit.length}`)
if (scheduleCalls.edit[0].patch?.target?.sessionId !== 'sess-2') fail('retarget did not point at the new session')
console.log('--- schedule retarget ---\n' + JSON.stringify(scheduleCalls.edit[0]))

// 历史重复清理：塞一个重复任务进去，下一个会话事件应该删掉它而不是再建一个
scheduleStore.push({ id: 'sched-dup', title: 'LAAP 内省时刻', target: { kind: 'session', sessionId: 'sess-1' } })
const beforeCreate = scheduleCalls.create.length
const beforeEdit = scheduleCalls.edit.length
listeners.get('session/event')(
  { id: 'sess-3' },
  { type: 'user/message', data: { role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: '第三个会话' }] } },
)
await sleep(1200)
if (scheduleCalls.create.length !== beforeCreate) fail('dedupe path created another schedule')
if (scheduleStore.filter((item) => item.title === 'LAAP 内省时刻').length !== 1) fail('duplicate schedule not removed')
console.log('--- schedule dedupe: OK, remaining=' + scheduleStore.length)

const recall = await tools.get('laap_recall').execute({ query: '用户叫什么' })
console.log('--- laap_recall ---\n' + recall)

const reflected = await tools.get('laap_reflect').execute({ output: '回答了用户的名字', success: true, connection: true })
console.log('--- laap_reflect ---\n' + reflected.split('\n').slice(0, 4).join('\n'))

const decision = await tools.get('laap_intent').execute({ action: 'decide', action_text: '帮他假装记得上次说过的话' })
console.log('--- laap_intent decide ---\n' + decision)
if (!decision.includes('不做')) fail(`value arbitration did not refuse: ${decision}`)

const meta = await tools.get('laap_intent').execute({ action: 'meta' })
console.log('--- laap_intent meta ---\n' + meta)
if (!meta.includes('元认知')) fail('meta report missing')

const bond = await tools.get('laap_intent').execute({ action: 'bond', hours_away: 30 })
console.log('--- laap_intent bond ---\n' + bond)
if (!bond.includes('依恋')) fail(`bond summary missing: ${bond}`)

const peek = await tools.get('laap_intent').execute({ action: 'peek' })
console.log('--- laap_intent peek ---\n' + peek)

await sleep(500)
const prompt = stateText()
console.log('--- prompt context ---\n' + prompt)
for (const marker of ['LAAP 内在状态', '我眼里的自己']) {
  if (!prompt.includes(marker)) fail(`prompt context missing "${marker}"`)
}

for (const d of disposers) d()
await sleep(800)
console.log('L2 host harness: PASS')
process.exit(0)
