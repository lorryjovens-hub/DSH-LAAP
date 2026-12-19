# Body Schema v2 (`laap.body.v2`)

Phase 1 of the cognitive architecture plan: an embodied self that is more than
a tool-capability ledger. The legacy `laap_body.BodySchema` remains the health
record (capabilities, actions, energy, interoception/exteroception); v2 adds an
explicit body graph plus efference-copy/agency and nociception wiring.

## File
`<state>/body/schema_v2.json`
- `bodies`: per-body record (`id`, `platform`, `role`, `online`, `capabilities`,
  `sensors`, `effectors`, `permissions`, `risk`, `registered_at`);
  root body `dsh` is created from the legacy BodySchema capabilities and its
  signal wiring; other bodies (phone/PC/robot later) are registered via adapter.
- `nerves`: legacy signal wiring imported from `BodySchema.wiring()` plus
  intrinsic v2 nerves: `efference.copy`, `action.echo`, `nociception`,
  `interoception`. Each stores producer/consumer/latency/arc/activity/last_at.
- `signals`: recent exteroception / interoception / proprioception /
  nociception entries (bounded 100 each), with `nociception_total`.
- `pending` actions + `actions` history (bounded 200): expected success vs
  actual success, expectation error, agency, match flag, error text.
- `agency` counters: actions, matches, sum/mean error, rate, last.

## Efference copy and agency
`begin_action(effector, expected_success, summary)` stores a prediction token
and touches `efference.copy`.
`finish_action(action_id, success, error, observed_success)` compares:
`error = |expected - actual|`, `agency = 1 - error`, `matched = error <= 0.35`.
Mismatch is not silently normalised: a confident prediction that fails gives
low agency and a nociception signal; a low-confidence surprise success gives
low agency but no nociception. Unknown action ids still record honestly with a
neutral 0.5 expectation.

## Integration
- Sidecar creates v2 in `_init_continuity_layer` (after legacy BodySchema).
- `tool_verify` records an action with the predicted confidence and the actual
  outcome; failures emit `body.nociception` stream frames, surprising results
  emit `body.error` frames.
- `state` exposes `body_v2`; `self_packet` carries a compact `body_v2`; prompt
  injection adds `我的身体图式：<line>`.
- sidecar `body_v2` op: `summary`, `register_body`, `record_signal`.
- Identity/voice/relationship kernels remain independent of body availability.

## Tests
`python sidecar/test_body_v2.py`: multi-body registration, signals/nociception
persistence, agency match/mismatch/surprise/orphan outcomes, sidecar integration
(register phone, record interoception, tool_verify action).

## Limits
This is a body-schema and feedback layer, not robotics control. Runtime signal
propagation across kernels (nervous system graph) and the unified dynamics loop
are the next phases; permissions remain host-authoritative.
