# Continuity Layer v1 — Conscious Stream, boot ritual, relationship clock

Goal: the model is replaceable; identity, experience, relationship and voice
belong to the LAAP kernel. This first milestone makes the stream and waking
ritual real infrastructure instead of prompt decoration.

## Conscious Stream (`laap.stream.v1`)

`<state>/stream/frames.jsonl` is an append-only, hash-chained journal. A frame
is one meaningful moment, not raw hidden reasoning:

```json
{"seq": 3, "ts": 1797709262.38, "kind": "perception.user",
 "content": "用户说：...", "affect": {"valence": 0.2, "arousal": 0.7, "emotion": "neutral"},
 "needs": {"autonomy": 0.05}, "attention": "explore", "salience": 0.6,
 "source": "user", "model_id": "", "session_id": "", "prev": "<sha256>",
 "digest": "<sha256>", "meta": {}}
```

Kinds currently recorded: `boot`, `gap`, `perception.user`, `perception.tool`,
`intention.commit`, `intention.close`, `action.result`, `reflection`, `sleep`.
`prev`/`digest` form a tamper-evident chain; `verify_chain()` checks sequence,
links and per-frame hashes. `model_id`/`session_id` are recorded per frame via
`--model-id` / `--session-id` (or env `LAAP_MODEL_ID` / `LAAP_SESSION_ID`) and
are metadata — never identity.

## Boot ritual

On every sidecar start, `_init_continuity_layer()`:

1. derives one `relationship_since` from the earliest reliable evidence
   (persisted value, cultivation first_seen, bond first_seen);
2. repairs the bond file if its `first_seen` was reset;
3. reads the stream tail, writes a `gap` frame if the offline gap ≥ 1 hour;
4. writes a `boot` frame containing origin (`new` / `state-restored` /
   `resumed`), previous frame gap, identity anchor check, inclusive days known,
   open commitments and the pending intention;
5. exposes `boot` in `state`; prompt injection shows
   `我的醒来：<line>` and stream frame count/chain tip.

`stream` sidecar op returns recent frames, summary, chain verification and the
boot packet.

## Relationship clock repair

Cause found: `Bond.touch()` called `init_bond("朋友")` on every turn because
`self.user_name` stayed empty, resetting `first_seen` and making the summary
"相识 0 天" while cultivation correctly showed 19 days. Fixed:

- `Bond.touch` only initializes when no bond file exists and reuses its user_name;
- `laap_relationship.relationship_since` picks the earliest evidence;
- `repair_bond_clock` rewrites `first_seen`/`total_days_known` (preserving
  interaction data) without inventing history;
- `days_since` uses inclusive calendar days, matching cultivation's life_line.

On a copy of the real state this repaired "相识 0 天" to "相识 19 天" and the
boot line reported the same 19 days.

## Honest scope

This is P0 of the continuity blueprint. Identity Kernel contracts, Voice Kernel
(style spec + exemplars + post-check), structured Relationship Kernel timeline,
model adapters / boot injection for other clients, and cross-model conformance
tests (N≥5) are still next. Bond closeness/total_interactions were historically
undercounted by the reset bug; only the clock was repaired, not fabricated
closeness. A functional stream is not a claim of phenomenal consciousness.
