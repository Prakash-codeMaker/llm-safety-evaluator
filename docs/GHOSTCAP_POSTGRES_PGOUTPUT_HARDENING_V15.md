# GHOSTCAP v1.5 — WAL retention and checkpoint recovery hardening

**Status:** implementation in progress; not a production-readiness or assurance claim.  
**Parent:** v1.4.0 durable PostgreSQL pgoutput checkpoints.  
**Scope:** single PostgreSQL database, one serialized observer, existing source-effect receipt format.  
**Non-goal:** changing or replacing the pinned EVID-04 finding.

## Why this milestone exists

v1.4 makes receipt creation resumable across the important checkpoint-fsync/slot-acknowledgement crash boundary. It does not make the local checkpoint rollback-resistant, provide an independent receipt archive, or guarantee that a persistent logical slot survives prolonged downtime, WAL-retention limits, primary failover, or loss of the checkpoint host.

A valid Ed25519 signature proves that a checkpoint was signed by the configured key. It does not prove that the checkpoint is the newest checkpoint ever signed. An attacker who can restore an older signed file can therefore attempt rollback. Do not describe signature verification alone as rollback protection.

## Current implementation in this branch

The first runtime slice is now implemented:

- `DurablePostgresPgoutputObserver.inspect_wal_health()` reads the signed checkpoint and inspects the live slot without creating, advancing, dropping or recreating it.
- The report checks source/database/slot identity, slot type/plugin/temporary/active state, `restart_lsn`, `confirmed_flush_lsn`, current WAL LSN, `wal_status`, and `safe_wal_size` when the column exists.
- It fails closed on a missing/lost/mismatched slot, unexpected active consumer, invalid LSNs, or a slot cursor beyond the signed watermark. An on-disk checkpoint ahead of the slot is reported as a recoverable warning; the health command itself does not reconcile it.
- `unreserved`, `safe_wal_size = 0`, and an operator-supplied low-water threshold are reported as critical conditions. Thresholds are explicit arguments, not guessed global defaults.
- Deterministic unit tests cover the evaluator. Live PostgreSQL integration testing is still required.

This slice does **not** yet implement the independent monotonic anchor, external receipt archive, crash-injection integration suite, or runbook. It does not make the local signed checkpoint rollback-resistant.

## v1.5 workstreams

### 1. WAL-retention health and fail-closed preflight

Add a read-only health inspection for the configured slot. It should report, when supported by the server version:

- slot existence, plugin, database, slot type, temporary/active state;
- `restart_lsn`, `confirmed_flush_lsn`, `wal_status`, `safe_wal_size`;
- current WAL LSN and the byte distance from `restart_lsn`;
- configured `max_slot_wal_keep_size` and relevant WAL storage headroom, clearly distinguishing database-reported values from host-level disk metrics.

Treat `wal_status = 'lost'`, missing slots, unexpected active consumers, identity mismatch, or a cursor ahead of the signed watermark as hard failures. Treat `wal_status = 'unreserved'` and a shrinking/low `safe_wal_size` as critical warnings or failures according to an explicit operator-configured threshold. Do not silently recreate a slot or advance it to recover from WAL loss.

PostgreSQL documents both `wal_status` and `safe_wal_size` in `pg_replication_slots` from PostgreSQL 13 onward. Feature-detect optional view columns through `pg_attribute` rather than interpolating a column that may not exist. The existing observer relies on `wal_status` to reject unusable slots; do not claim support for pre-13 servers unless that baseline check is redesigned. On supported servers, a missing `safe_wal_size` metric must be reported as unavailable, not treated as zero.

### 2. Independent monotonic checkpoint anchor

Introduce an optional anchor interface with an explicit trust boundary. The anchor must persist at least:

- stable source identity, database, slot and observer identity;
- monotonically increasing checkpoint generation;
- previous checkpoint digest and current checkpoint digest;
- acknowledged LSN and last signed watermark;
- last call ID and receipt digest.

The anchor update must be compare-and-swap (expected generation + expected previous digest), durable, and independently protected from the checkpoint directory and its administrator. Suitable implementations may include a separately administered append-only evidence service or a transactional store with distinct credentials and retention controls.

Do not implement a local second file and call it independent rollback protection. Do not claim rollback resistance when the anchor is unavailable. In anchored mode, any generation decrease, digest mismatch, missing predecessor, or anchor/checkpoint disagreement must fail closed and require operator recovery. Define the crash ordering and reconciliation protocol before enabling writes.

### 3. Append-only receipt archive

The checkpoint's `last_receipt` is a retry cache, not an evidence archive. Add an archive adapter that durably stores every receipt before replacing the checkpoint's last-receipt fields. Each archive record should be keyed by source identity + call ID and include the dispatch digest, tool-result digest, receipt digest, commit LSN and checkpoint generation.

The adapter must enforce idempotent insert semantics: same key and same digest returns the existing record; same key with different digest is a hard conflict. Archive failure must prevent slot acknowledgement. Keep the local receipt in the signed checkpoint until archive success is confirmed.

### 4. Crash and fault-injection coverage

Add deterministic tests for crashes/failures at each transition:

1. slot created, initial checkpoint not yet written;
2. initial checkpoint written, before source transaction;
3. source transaction committed, before observation;
4. receipt decoded/signed, before checkpoint temp-file fsync;
5. temp file fsynced, before atomic replace;
6. atomic replace completed, before directory fsync;
7. checkpoint durable, before archive write;
8. archive durable, before slot acknowledgement;
9. slot advanced, before acknowledgement state is reconciled in the checkpoint;
10. process restart with slot behind, equal to, or beyond the signed watermark;
11. missing, lost, unreserved, or recreated slot;
12. restored older but validly signed checkpoint;
13. concurrent observer process and concurrent source writer;
14. checkpoint/key/archive permission, ownership, symlink and corruption failures.

For each case assert: no unsigned receipt is emitted; no acknowledged WAL is ahead of independently durable evidence; retries are idempotent; ambiguous states fail closed with actionable diagnostics.

### 5. Operational runbook and telemetry

Document alert thresholds as operator configuration, not universal constants. Include:
- slot health and WAL-retention trend;
- time since last successful observation;
- oldest unarchived receipt;
- checkpoint generation and anchor agreement;
- archive write/verification failures;
- observer lock contention;
- explicit manual recovery steps for lost slot, lost key, lost checkpoint, anchor mismatch and primary failover.

Never automatically drop/recreate a persistent slot, skip an LSN range, or reset the anchor as a generic recovery action.

## Required invariants

1. A source transaction is not considered observed until a signed receipt is durable in the evidence archive and checkpoint.
2. The logical slot is not advanced beyond the highest LSN covered by durable evidence.
3. A retry for an already archived call returns the exact archived receipt; conflicting dispatch/result data is rejected.
4. Checkpoint signatures establish authenticity, not freshness. Freshness requires the independent monotonic anchor.
5. WAL loss is an explicit evidence gap, not a recoverable success.
6. Every automated recovery path is bounded by a verified source identity and monotonic cursor.
7. EVID-04 historical evidence remains immutable; new findings are additive and separately identified.

## Acceptance gates

- PostgreSQL 16, 17 and 18 integration matrix passes for supported features.
- Unit tests cover version-aware slot-view feature detection and threshold calculations.
- Fault-injection suite covers every transition above.
- Rollback test restores an older validly signed checkpoint and proves anchored mode rejects it.
- Archive idempotency/conflict tests pass under concurrent retries.
- A WAL-loss test proves the observer emits no receipt and does not recreate/advance the slot.
- Documentation clearly labels single-host mode as not rollback-resistant and documents the independent anchor's failure modes.
- Security review verifies anchor credentials and administration are separate from checkpoint-host control.
- No claim of production readiness, independent certification or HA support is made until those gates pass.

## Implementation sequencing

1. Add read-only, version-aware slot health inspection and unit tests.
2. Add archive protocol and idempotency tests.
3. Specify and review anchor protocol, including crash ordering, before implementing an anchor backend.
4. Add fault-injection integration tests.
5. Publish runbook and update the v1.4 limitations.

This document records the proposed v1.5 scope only. It does not imply these features are implemented or tested.
