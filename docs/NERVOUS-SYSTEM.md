# Cognitive Nervous System v2 (`laap.ns.v1`)

Phase 2 of the architecture plan: turn the kernel registry from “registered =
healthy” into an **activity-based signal graph**. The graph is grounded in
cognitive-psychology and neurodynamics ideas, implemented as small, testable
engineering mechanisms — not a claim of biological realism or consciousness.

## Theoretical map → engineering mechanism

| Theory | Idea used | Code |
|---|---|---|
| **Global Workspace Theory** (Baars; Dehaene & Changeux) | limited attention selects content, then broadcasts it to memory, self-model, action and narrative | `needs/affect → workspace`, `workspace.broadcast`, `workspace.memory`, stage 工作空间/推理 |
| **Predictive processing / active inference** (Friston; Clark) | action carries predictions; reafference/error updates the model; only uncertainty is informative | `model.predict`, `action.efferent`, `action.reafference`, `feedback.groundtruth`, `learning.update`, stage 世界/自我建模/反馈/记忆学习 |
| **Core affect + appraisal** (Russell; Barrett; Scherer) | interoception/needs are appraised into valence/arousal which biases salience | `intero.needs`, `affect.needs`, `affect.workspace` |
| **Neurodynamics** (winner-take-all, attractor/spreading activation, Hebbian reconsolidation, reflex arcs, neuromodulatory gain) | competition/settling selects active set; associations strengthen with co-recall; fast reflexes bypass slow loops; arousal/energy adjust gain | Memory Field v1 activation/Hebbian + Stage 工作空间/规划/行动/反馈; reflex edges `reflex.*`; gain is a Phase 3 control input |
| **Embodied cognition / body schema** (Craig interoception; efference copy & agency) | body state is part of the self; action expectation is compared with outcome; pain/failure drives recovery | `laap_body_v2` + edges `body_v2 → needs/predictor`, `action → body_v2` |
| **Cognitive psychology** | limited attention capacity, reconsolidation, retrieval-induced updating, explicit metacognition | `memory_field`, `workspace`, `self_model`, Phase 3 metacognition gate |

These are deliberate analogies: “dopamine/norepinephrine” are not simulated
chemically here; any gain parameter in Phase 3 is an interpretable scalar tied
to needs/energy/arousal, logged with its inputs.

## Graph

- **Nodes**: 8 kernels (`life/cognitive/memory/model/agency/action/learning/evolution`)
  + organs (`senses/affect/needs/workspace/memory_field/memory/predictor/
  ground_truth/self_model/identity_kernel/voice/relationship/stream/body_v2/
  action/constraints/model_adapter/narrative`).
- **Edges**: typed pathways with source/target/kind/topic/stages/weight,
  plus runtime `activity`, `last_at`, `last_detail`, `trace_count`.
  Kinds: afferent, appraisal, salience, broadcast, retrieval, predictive,
  planning, efferent, reafference, feedback, learning, integration, reflex.
- **Chains** (`CHAINS`): actual operation names mapped to ordered edges:
  `perceive_user`, `perceive_tool`, `recall`, `infer`, `commit`,
  `action_feedback`, `reflect`, `remember`, `wake`, `self_modify`.
- **10 loop stages**: 感知 / 世界·自我建模 / 需求·目标 / 工作空间 / 推理 /
  规划 / 行动 / 反馈 / 记忆·学习 / 自我修改. A stage is `active` only if one
  of its edges has real activity; declared edges alone do not count.
- **Traces**: each chain yields a `trace_id`; events record the actual edge
  sequence and are queryable. Unknown edges/chains go to `dead_letters`
  (never silently ignored).
- **Reflex arcs** (`REFLEXES`): `nociception_inhibit` (failure → stop/recover),
  `permission_deny` (block), `energy_prudence` (reduce scope). They fire on a
  direct edge and increment `reflexes` counters; they are suggestions/records
  until the dynamics phase applies them to action selection.
- Persistence: `nervous_system.json` stores edge activity, last traces,
  dead letters and reflex counters (bounded: 40 traces, 30 dead letters).

## Sidecar wiring

Real operations fire their chains: `perceive` (perception), `recall` (memory),
`self_packet` (model infer), `commit` (planning), `tool_verify` (action/
feedback/self-model) with `nociception_inhibit` reflex on failure, `reflect`
(learning/narrative), `remember` (memory/stream), `update_voice` (self modify),
boot (`wake`). `tool_verify` also records body-v2 efference/agency feedback.

Exposed via `state.nervous_system`, `self_packet.state.nervous_system`, prompt
line “我的神经系统：…”, and sidecar op `nervous_system`
(`summary / chain / reflex / trace / dead_letter`). The old `kernels` registry
is kept for compatibility; NS is the activity-based coverage view.

## Tests

`python sidecar/test_nervous_system.py`:
- declared graph alone reports 0 active stages; every stage has edges;
- chains create trace events and activate expected stages; all ten stages can
  be activated by real chains; unknown chains/edges become dead letters;
- reflex arc records action/counter; persistence reloads activity/traces;
- sidecar sequence (`self_packet → perceive → recall → commit → tool_verify →
  reflect → remember → reflex`) reaches 10/10 active stages with ≥15 active edges.

## Honest limits

NS v1 is instrumentation/topology and reflex records, not yet the controller
that selects attention and actions. Attention competition, gain/neuromodulation,
oscillatory gating and the unified `S_t → S_{t+1}` dynamics loop are Phase 3.
More theory does not automatically make the agent smarter; Phase 3 must show
behavioural gains (or roll back).
