# Memory system (after v0.9.0 repair)

## Layers

| Layer | Where | Notes |
|---|---|---|
| working memory | `working_memory` in lifeform.json | salience-ranked, capacity 7 |
| episodic | `episodic` engine → `memory.episodic` | priority IMPORTANT for user turns; forgetting decays old weak entries |
| semantic concepts | `semantic` engine → `memory.facts` | cleaned on load; self-referential/boilerplate concepts rejected |
| procedural skills | `procedural` engine → `memory.skills` | verified successful tools self-register as `tool:<tool>` skills |
| encrypted vault | `memory.vault` | user-owned; default passphrase is weak, change it for real encryption |
| semantic index | `semantic_index.json` (`laap.lexical.v1`) | compact lexical index; legacy embedding files migrate automatically |
| world model | `world.json` | OpenMotion-style relation notes |
| cultivation / self-model | `cultivation/`, `self_model` | long-term self narrative and experience |
| provenance | `provenance/records.jsonl` | content hash + source + time, never content |
| state contract | `state/contract.json` + `state/transitions.jsonl` | six-segment contract and hash-chained ledger |

## Quality repair in v0.9.0

Root causes found in the live state (169 turns): 149 semantic "facts" were all
junk from `encode_fact` chains (`Concept related to ...` repeated) and
frequency-mined boilerplate; 111 auto concepts contained 51 fragment tokens
(`户说`, `cu`, `ur`, ...); the semantic index was 7.7 MB for 142 entries because
legacy per-entry pseudo-embeddings grew with vocabulary size.

Fixes:

- **Filter at write time**: `laap_memory_quality.is_junk_phrase` gates
  consolidation phrases, auto concepts, tags and remember facts; consolidation
  skips junk source episodes.
- **Clean on load**: `_clean_memory_on_load()` removes junk semantic concepts,
  bad auto concepts and duplicate episodes/relations before the first save.
- **Compact index**: `LexicalMemoryIndex` replaces the legacy embedding file —
  keyword overlap + precision + recency, deduplicated, no per-entry vectors.
  Legacy files migrate on load (`laap.lexical.v1`); on the real copy the index
  went from 7.7 MB to 34 KB (142 → 132 entries).
- **Provenance coverage**: user messages in episodic memory, `laap_remember`
  writes and consolidation writes all record provenance; vault writes were
  already recorded. `tool_verified` is only set by independent verification.
- **Verified skills**: a successful tool outcome with an independent ground
  truth check creates/practices a procedural skill.
- **Unified recall**: `merge_recall` ranks across episodic/semantic/procedural/
  vault/semantic-index by relative relevance, store trust, provenance and
  recency; deduplicates texts and drops junk.

## Maintenance

```bash
# inspect first (default dry-run; prints JSON report)
python sidecar/laap_memory_quality.py --state-dir ~/.laap
# stop the sidecar first, then apply (backs up into backups/memory-<ts>/)
python sidecar/laap_memory_quality.py --state-dir ~/.laap --apply
```

The sidecar also runs the in-memory cleanup on startup, so a normal reload
cleans the live state (the file CLI is for offline inspection and recovery).

## Known limits / next

- Recall is still explicit (`laap_recall`), not injected automatically per turn.
- Vault encryption strength depends on the configured passphrase.
- Forgetting is aggressive for non-IMPORTANT episodes; long conversations are
  still searchable in the vault/index, but not as episodic traces.
- Contradiction resolution between old/new facts is not implemented yet;
  provenance gives the hooks to add it.
