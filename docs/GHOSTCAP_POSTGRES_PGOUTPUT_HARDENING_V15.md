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
- Deterministic unit tests cover the evaluator.
- The independent anchor/archive adapter is implemented in `postgres_pgoutput_evidence.py`. It uses a separate PostgreSQL DSN, an append-only receipt table, immutable signed checkpoint snapshots, and a generation/digest compare-and-swap anchor head.
- In anchored mode, one remote database transaction writes the receipt, appends the signed checkpoint snapshot, and advances the anchor. The local checkpoint is written only after that transaction commits; the PostgreSQL logical slot is acknowledged only after the local checkpoint is durable.
- On restart, the observer validates the signed snapshot chain and reconciles a missing/stale local checkpoint from the external anchor. A valid older local checkpoint is not accepted as current. A previously anchored local state with a missing external anchor fails closed.
- The evidence writer is checked at runtime: it must be a non-superuser, must not own the evidence tables or schema, and is limited to SELECT/INSERT on the receipt/snapshot tables plus SELECT/INSERT/UPDATE on the anchor head. The writer cannot UPDATE/DELETE/TRUNCATE archived receipts or checkpoint snapshots.
- The latest archived receipt is cross-checked against the signed checkpoint and anchor head on recovery.
- Live PostgreSQL 16/17/18 integration tests and the full CI matrix are still required for the new anchored path.

The external store must be administered separately from the source/observer host. The code checks that the evidence and source DSNs resolve to different PostgreSQL server address/port pairs unless the explicit test-only override is enabled. This runtime check does not prove organizational independence: production operators must also use separate administrators, credentials, backups and retention controls. A same-server evidence database is used only in the integration tests and is not a production trust boundary.

## External evidence-store setup

Create the evidence database on a separately administered PostgreSQL server. Create a dedicated non-superuser login (the example name below is fixed by the supplied migration file):

```sql
CREATE ROLE ghostcap_evidence_writer
  LOGIN PASSWORD '<store this outside the repository>'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
CREATE DATABASE ghostcap_evidence_db;
GRANT CONNECT ON DATABASE ghostcap_evidence_db
  TO ghostcap_evidence_writer;
```

Connect to `ghostcap_evidence_db` as its administrator, then apply `integrations/source_observer/sql/001_pgoutput_evidence_store_v15.sql` as the evidence database administrator. The administrator, not the runtime writer, must own the schema and all evidence tables. The migration creates:

- `checkpoint_anchor_heads`: one current head per source/slot, advanced with a generation + digest compare-and-swap;
- `checkpoint_snapshots`: a signed, append-only snapshot for every generation; and
- `receipt_archive`: an append-only receipt record keyed by source identity + call ID.

Set `GHOSTCAP_PGOUTPUT_EVIDENCE_DSN` to the writer-role connection string. Pass it to the observer:

```python
import os

observer = DurablePostgresPgoutputObserver(
    observer_dsn=source.observer_dsn,
    schema=source.schema,
    publication_name=source.publication_name,
    signing_key_file="./postgres-source-observer-ed25519.pem",
    checkpoint_file="./private-state/postgres-observer.json",
    slot_name="gcap_orders_observer",
    evidence_dsn=os.environ["GHOSTCAP_PGOUTPUT_EVIDENCE_DSN"],
    evidence_schema="ghostcap_evidence",
)

# First-time setup (or explicit one-time v1.4 migration) only:
observer.initialize(bootstrap_evidence_anchor=True)

# Normal restarts after the remote anchor exists:
observer.initialize()
```

The bootstrap flag is deliberately per-call. If both the local checkpoint and external anchor are absent, initialization fails closed unless first-time bootstrap is explicitly requested. If an anchor had existed but is now missing, the observer refuses to create a replacement history. A valid older signed local checkpoint is reconciled from the current external anchor, not accepted as the latest state.

The constructor defaults to rejecting an evidence DSN on the same PostgreSQL server as the source. The `allow_same_evidence_server_for_testing=True` override is only for local/CI integration tests; never enable it in a deployment. The migration can also be rendered for a custom schema/role by calling `render_evidence_schema_sql(schema, writer_role)` and applying the result as the external database administrator.

## Anchored write and recovery ordering

For each newly observed source call, the anchored path now performs:

1. Decode and validate the committed pgoutput transaction and sign the receipt.
2. Build checkpoint generation N+1, binding it to generation N's digest.
3. In one evidence-database transaction: insert the immutable receipt record; insert the signed checkpoint snapshot; compare-and-swap the anchor head from the expected generation/digest to N+1; commit.
4. Durably replace and fsync the local signed checkpoint.
5. Advance the PostgreSQL logical slot no farther than the receipt's signed watermark.

The slot is never advanced if the evidence transaction or local checkpoint write fails. If the process stops after step 3 but before step 4, restart verifies the external snapshot chain and restores the local checkpoint before reconciling the slot. If the slot is behind a checkpoint already committed to the anchor, the bounded existing recovery path advances it to the stored target. If the external anchor is unavailable or inconsistent, the observer fails closed.

The external writer can update the single anchor-head row, but it cannot update/delete/truncate receipt or snapshot history. The observer verifies every successor snapshot from the locally trusted generation and fails if the head does not match the complete available chain. The external database administrator remains a trusted control plane; a compromised administrator, evidence host, signing key, or backup system is outside this protection boundary.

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

The optional PostgreSQL anchor is implemented in anchored mode. It persists stable source/database/slot/observer identity, a monotonic generation, predecessor/current checkpoint digests, acknowledged LSN, watermark, last call ID and receipt digest. The generation and digest update uses a transactional compare-and-swap.

The evidence writer is separate from the checkpoint host and is prevented from mutating historical receipt/snapshot rows. Runtime validation rejects a same-server evidence DSN by default. Organizational independence still depends on separate administration, credentials, backup and retention controls outside this repository.

Do not use a local second file as rollback protection. If the external anchor is unavailable, missing after prior anchoring, or inconsistent with the signed snapshot chain, writes fail closed. A stale but valid local checkpoint is reconciled to the latest externally anchored signed snapshot; it is never allowed to reset the anchor.

### 3. Append-only receipt archive

The checkpoint's `last_receipt` remains a retry cache, not the evidence archive. The external PostgreSQL adapter now stores each receipt keyed by source identity + call ID, including dispatch digest, tool-result digest, receipt digest, commit LSN, watermark and checkpoint generation. The archive is written atomically with the new signed checkpoint snapshot and anchor CAS.

The observer returns the exact archived receipt on retry through checkpoint recovery. A duplicate call ID with different dispatch/result data is rejected before a new receipt is issued. The evidence writer cannot update/delete/truncate archive rows; the runtime also checks the latest archived row against the signed checkpoint during recovery.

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

## Implementation sequencing and remaining work

1. Read-only WAL health inspection and deterministic evaluator tests: implemented.
2. External PostgreSQL anchor and append-only receipt archive adapter: implemented.
3. Receipt/checkpoint/anchor atomic transaction and local rollback recovery: implemented; live integration validation is pending on the current PR head.
4. Full fault-injection matrix, live PostgreSQL matrix results for the anchored path, WAL failover/retention runbook, and independent security review: not yet complete.

The v1.5 branch contains the first two runtime slices. It is not production-ready and does not claim HA, organizational independence, independent certification, or end-to-end coverage beyond the pinned PostgreSQL fixture.
