# LAAP State Contract v1

`sidecar/laap_contract.py` defines one compact, deterministic projection of the
persistent sidecar state. It is the shared boundary between the LLM, tools,
bodies and any future runtime — not a new brain and not a second state store.

## Segments

| Segment | Meaning | Current source |
|---|---|---|
| `identity` | who persists across models/sessions/devices | persona, identity anchor/fingerprint, continuity, turns |
| `memory` | memory layers + provenance summary | episodic/facts/skills counts, vault stats, consolidation/forgetting counts, provenance counts |
| `world` | world-model/belief summary | entity/relation/note counts |
| `goals` | needs, urgencies, pending intention, commitments, purpose | PSI snapshot/core, drive pending + open commitments (with `due`), purpose summary |
| `body` | attached bodies/capability summary | body capabilities, wiring count, success rate, action count |
| `constraints` | values, boundaries, authority | values + weights, value-violation count, control boundary, kernel loop status, `authority: "dsh-host"` |

`schema` is `laap.state.v1`. `digest()` is SHA-256 over canonical sorted JSON.
Old state directories are projected on read; the contract does not replace
`lifeform.json`, it borrows its fields.

## Transition ledger

Every save whose contract digest changed appends one line to
`<state>/state/transitions.jsonl`:

```json
{"at": 1797702601.0, "digest": "<sha256>", "kind": "save", "prev": "<previous sha256>", "schema": "laap.state.v1", "seq": 1}
```

`<state>/state/contract.json` always holds the latest canonical contract.
`verify_files()` / `TransitionLog.verify()` check sequence numbers, the
`prev` chain and that the latest snapshot matches the chain tail. The ledger
starts at seq 1 for a new or upgraded state directory; pre-existing history is
not retroactively covered. The ledger hashes the compact contract, not every
private memory; full state backup is the port tool below.

## Sidecar ops

- `contract` — returns `{schema, digest, contract, verify}` (read-only; current
  state projected fresh, ledger verified).
- `provenance` — returns provenance counts/verified total/recent labels.
- `state` includes `contract: {schema, digest, transitions}`.

## Memory provenance

`<state>/provenance/records.jsonl` stores only content hash + source + time +
optional ref/note (never the content itself). Sources:

- `user_said` — the user said it
- `tool_verified` / `external_verified` — independent evidence
- `self_inferred` — model inference/reflection (default)

`laap_remember` accepts an optional `source`; vault writes record provenance
automatically (user messages are `user_said`). The contract's `memory.provenance`
carries counts and the verified total. Provenance is traceability, not
authentication.

## Export / import / migration

`sidecar/laap_port.py` works offline:

```bash
python sidecar/laap_port.py export --state-dir ~/.laap --out ~/laap-backup.tar.gz
python sidecar/laap_port.py import --bundle ~/laap-backup.tar.gz --state-dir ~/.laap-restored
```

The bundle contains `manifest.json` (file list, byte sizes, SHA-256, contract
digest), `contract.json`, and `state/` with the state directory. Import
validates schema, paths (no absolute/.. escapes or links), sizes, checksums,
then verifies the copied ledger. It refuses a non-empty target unless
`--force`. Stop the sidecar for a fully consistent snapshot; the tool never
contacts the network. Memory is user-owned: export it, move it, or restore it
without lock-in.
