# Cognitive Dynamics Engine v1 (`laap.dynamics.v1`)

Phase 3 of the architecture plan. This module turns the cognitive wiring into
a per-turn dynamics cycle: candidate signals compete for a limited global
workspace, the winners are broadcast, and the cycle's attention/gain/confidence
become explicit and inspectable. It is grounded in established frameworks as
**engineering analogies**, not biological realism or a claim of consciousness.

## Theory → mechanism

| Framework | Mechanism used | In code |
|---|---|---|
| Global Workspace (Baars; Dehaene & Changeux) | limited capacity selection + broadcast | `compete()` selects ≤4 items; `DynamicsEngine.cycle()` emits broadcast, focus, mode |
| Predictive processing / active inference (Clark, Friston) | prediction error / precision biases priority | `neuromodulatory_gains(prediction_error=...)`; perception/body/need candidates |
| Core affect + appraisal (Russell; Barrett; Scherer) | deficits, valence/arousal and nociception weight attention | gains + candidate bases |
| Neurodynamics | recurrent softmax with winner-take-all amplification and global inhibition; neuromodulator-like gains | `compete(..., steps=4, inhibition=.35)`; `norepinephrine/dopamine/serotonin/oxytocin` scalars |
| Cognitive psychology | limited capacity (~4 chunks), retrieval into working memory, uncertainty awareness, suggestions not compulsion | `WORKSPACE_CAPACITY=4`; top memory candidates added to WM; `confidence`, `uncertain`, `suggestion` |
| Embodiment | nociception / body failure becomes a high-priority candidate | body-v2 `nociception_recent` → `body` candidate → `recover_or_verify` mode |

The “neuromodulator” names label interpretable scalars:
- norepinephrine (alerting/salience) rises with need deficit, arousal, nociception, prediction error;
- dopamine (approach) rises with growth/autonomy deficits and positive valence;
- serotonin (caution) rises with nociception and negative valence;
- oxytocin (social salience) rises with relatedness deficit and positive valence;
all clamped to 0.5–2.0 and logged with their inputs. They are not chemical claims.

## One cycle

Inputs: current text/role/salience, need deficits, affect (valence/arousal),
memory-field activation results, workspace candidates (needs, commitments,
pending intentions, offline return…), body-v2 nociception, prediction error.

1. Build candidate list: current perception (for user turns), workspace
   candidates, activated memory items (from Memory Field), and a body
   nociception candidate when present. Dedupe by id.
2. Compute gains; candidate priority = base × kind-gain + verified bonus.
3. Settle attention: softmax → recurrent winner-take-all amplification with
   global inhibition → softmax, 4 steps. Take top 4 as `broadcast`.
4. Derive `focus` (top item), `mode` and `suggestion`:
   - body → `recover_or_verify` (stop and check/recover);
   - commitment/intention → `follow_through` (confirm timing/authorization);
   - memory → `recall_grounded` (treat as cue; declare uncertainty);
   - need → `need_directed` (can act, don't turn it into a broadcast);
   - otherwise → `respond` (judge first, then expand; verify if unsure).
5. Confidence = focus attention; `uncertain = confidence < 0.35 or no focus`.
6. Persist cycle (last 20 history). Sidecar adds top memory broadcasts to
   working memory (`浮现：…`), writes a `dynamics.cycle` stream frame, and
   exposes `state.dynamics` / prompt line “此刻的认知动力学”.

Suggestions are **recorded**, not yet enforced as autopilot; the next step is
closed-loop control (attention priority → intent/action gate) plus behavior
metrics.

## Integration

- Initialized in `_init_continuity_layer`; every `perceive` runs one cycle
  after memory-field encoding, body updates and nervous-system firing.
- Memory-field activation during perception is automatic recall; it does not
  reconsolidate (only explicit `recall` reinforces).
- `state.dynamics`, `self_packet.state.dynamics`, prompt injection,
  `dynamics.cycle` stream frames; sidecar op `dynamics` (`summary/cycle`).
- The nervous system records the same operations via chains; the two views are
  complementary (NS = pathway activity, dynamics = selection/broadcast).

## Tests

`python sidecar/test_dynamics.py`: gain ranges/monotonicity, attention
competition capacity/dedup/normalization, mode selection for body/memory/
commitment/need, cycle persistence, sidecar perceive → cycle → stream frame.

## Honest limits

This is a small interpretable dynamics prototype: no neural mass simulation,
no oscillatory coupling, gain inputs currently omit a reliable energy signal,
and suggestions do not yet drive actions. Theory alone does not make the agent
smarter; the next phase must tie attention to decisions and verify behavioral
gains (continuity, error repetition, calibration, identity/voice consistency).
