# Memory Field v1 (`laap.memory_field.v1`)

Memory Field is the first runnable step beyond RAG-style top-k retrieval. It
treats memory as a dynamic process: traces are gated at encoding, linked in a
graph, activated by a cue plus current need deficits, and reconsolidated when
recalled. It is deliberately explainable — no neural network is involved.

## What is implemented

- **Trace graph** (`memory_field.json`): nodes have kind (episode/fact/skill/
  belief), source, verified flag, confidence, valence, need tags, timestamps,
  strength and recall/reconstruction counts. Associative edges form on lexical
  overlap (Hebbian weights from co-recall are added on reinforcement).
- **Encoding gate**: `MemoryField.encoding_gate(surprise, need_relevance,
  affect, verified, commitment)` weights 0.35 / 0.30 / 0.20 / 0.10 / 0.05 and
  stores only at score ≥ 0.42. Sidecar user turns pass prediction error,
  explicit need keywords + current dominant-need deficit, affect and posture.
  This is the start of surprise-gated encoding; raw stores are unchanged.
- **Spreading activation**: `activate(cue, need_weights)` seeds nodes by query
  token coverage, then iterates 5 synchronous steps:
  `a_i ← clamp(0.55·a_i + 0.45·seed_i + 0.35·Σ_j w_ij·a_j)`, followed by global
  inhibition. Nodes with no query token can surface through edges; activation
  is biased by node need tags × current need deficits, confidence and recency.
- **Metamemory**: recall returns `memory_confidence` and `uncertain` (based on
  top activation, query coverage, verified fraction, margin), plus a
  `reconstructed=true` marker for field results.
- **Reconsolidation**: each successful recall strengthens surfaced traces and
  adds/increments co-recall edges between the top recalled nodes.
- **Sync**: on load, the field projects episodic traces, semantic concepts,
  procedural skills and up to 200 vault entries; duplicates are merged by
  kind + content hash. New user turns enter through the encoding gate.

## Integration

- sidecar `recall` now queries the field, merges `field` results with the other
  stores via `merge_recall`, and reinforces the active set.
- sidecar `state` exposes `memory_field` stats (nodes, edges, kinds, gate
  stored/skipped, bytes).
- verified tool successes write a `tool:<tool>` skill node.
- `laap_recall` tool output shows field confidence, uncertainty and
  reconstruction notes; the renderer labels `field` results as 浮现.

## Observed on a copy of the real state (before live reload)

- field sync: 20 episodic + 135 vault nodes, 885 edges, ~155 KB; startup ~1 s;
- recall "项目": field results ranked first, overall field confidence 0.814,
  `uncertain=false`, `reconstructed=true`; other stores still contribute;
- memory cleanup on load removed 145 junk concepts / 36 junk auto-concepts.

## Tests

```bash
python sidecar/test_memory_field.py
```

Covers gate weights, activation through an edge without query overlap, need
bias, metamemory uncertainty, reconsolidation + persistence, observe gate
statistics, and sync/junk skipping.

## Honest limits

This is v1, not consciousness and not a validated cognitive model. Spreading
activation is lexical; conflict detection, temporal belief maintenance,
reconstruction provenance records, generative replay and behaviour-level A/B
validation are still to do. The useful claim right now is narrow: recall is an
emergent associative process with inspectable confidence, not a static top-k
lookup.
