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
- Persistent-slot acknowledgement now consumes the already-peeked logical WAL with `pg_logical_slot_get_binary_changes` only after the external evidence transaction and local signed checkpoint are durable. When issuing a new receipt, the consumed `(LSN, XID, payload)` rows must exactly match the earlier validated peek; checkpoint-ahead recovery consumes only through the signed target. Both paths require `confirmed_flush_lsn` to equal the durable commit boundary, preserving the evidence-before-acknowledgement order while allowing PostgreSQL's logical slot-sync worker to observe an active decoding consumer.
- The expanded anchored observer/fault-injection branch passed the PostgreSQL 16/17/18 CI matrix on commit `3549f24b62e3493ef61383ecee03ad60b4fe0907` in [run #52368931716](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52368931716): each version passed 4 evidence helper tests, 10 WAL-health tests, 5 filesystem fault-injection tests and 28 live PostgreSQL integration tests (141 successful test executions total).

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

A focused fault-injection slice has been added:

- Local checkpoint save fails during temp-file creation, temp-file fsync, atomic replacement, and directory fsync. Tests assert the old signed file remains before replacement, temporary files are cleaned up, and an error after replacement is not mistaken for successful durable completion.
- The external evidence transaction is forced to fail at checkpoint-snapshot insertion after the receipt insert. The test asserts the PostgreSQL transaction rolls back the receipt, leaves the anchor at its old generation, and does not acknowledge the source slot.
- An injected failure immediately before slot acknowledgement verifies that the receipt/archive and checkpoint are durable and that restart returns the exact receipt after reconciling the slot.
- A real child-process exit immediately after the external evidence transaction commits verifies that the next process recovers the signed remote snapshot, repairs the old local checkpoint, reconciles the lagging slot, and returns the single archived receipt.
- A real child-process exit immediately before atomic checkpoint replacement (after the temporary file is written and fsynced) verifies that the old signed checkpoint remains intact, the unacknowledged WAL is replayable, and a fresh observer can complete the same call.
- Two independent processes racing on the same checkpoint and call verify that the owner-only lock serializes writers and both callers receive the exact same receipt, with the logical slot left inactive.
- Two overlapping source-writer transactions commit distinct call contexts before observation. The persistent-slot reader peeks without consuming, decodes only the earliest complete XID, and leaves later XIDs pending for subsequent observe() calls. The caller must supply dispatch/result pairs in commit order; an out-of-order pair fails closed without changing the checkpoint or advancing the slot.
- The ordered-drain integration test verifies that two already-committed XIDs each receive their own signed receipt and external archive generation, that the slot cursor equals the first receipt's commit LSN after the first call and the second receipt's commit LSN after the second call, and that an uncommitted transaction produces no receipt or acknowledgement. Temporary one-shot streaming mode retains its strict whole-window single-XID behavior.
- A dropped anchored slot test verifies the observer fails closed and does not silently recreate the slot.
- A dedicated isolated PostgreSQL WAL-retention drill runs with `max_slot_wal_keep_size=1MB`, generates more than 32 MiB of real WAL in a separate database on the same cluster, and forces a checkpoint. It asserts PostgreSQL marks the persistent slot `wal_status='lost'`, the read-only health check returns a hard failure, ordinary initialization refuses recovery, the lost slot is not recreated, and the signed checkpoint/confirmed LSN remain unchanged.
- A disposable primary/physical-standby drill plus a third PostgreSQL evidence-server container performs a hard source-primary-container kill and a real `pg_promote(false)` on the standby. The source primary and standby use physical streaming replication; the evidence database runs in a separate container and is not part of that physical replication stream. The failover observer is constructed without the same-server testing override, so its normal evidence/source server-separation guard must pass before initialization. PostgreSQL 17/18 configure `synchronized_standby_slots`, `sync_replication_slots`, `hot_standby_feedback`, and a physical replication slot. A temporary logical slot on the standby advertises its `catalog_xmin` through hot-standby feedback while the primary failover slot is established and consumed through two separately receipted XIDs. The drill requires the standby copy to be `failover=true`, `synced=true`, `temporary=false`, not invalidated, and WAL-valid before killing the primary. After promotion, the observer reconnects to the still-running independent evidence container at the same DSN, demonstrating that the anchor is not restored from the source-primary cluster.
- After PG17/18 promotion, the test verifies the promoted slot remains persistent and logical, normal anchored initialization recovers the exact generation-two checkpoint and receipt, retry returns the same receipt, and a new source transaction is receipted on the promoted primary as generation three with a matching external anchor/archive. Both versions reported `logical_continuity_verified`.
- PostgreSQL 16 executes the same real physical promotion without native synchronized logical failover-slot support. The promoted server has no usable logical slot, so the observer must fail closed without recreating a slot or changing the signed checkpoint; the test reports `promoted_but_observer_failed_closed`.
- Existing tests also cover remote-commit/local-checkpoint recovery, stale-but-valid local checkpoint rollback restoration, evidence-store outage, conflicting retries, archive immutability, and one-time bootstrap.

The exact tested branch head `ab9792ff9d35f330449e1fc58e0481ef5a1c6b65` passed the PostgreSQL 16/17/18 push matrix in [run #52464614683](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52464614683), the PR matrix in [run #52464623679](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52464623679), and the PR-triggered OpenAI Agents SDK reference workflow in [run #52464623709](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52464623709). All three workflows passed on that exact source/test head. Per PostgreSQL version, CI passed 4 evidence helper tests, 10 WAL-health tests, 5 checkpoint filesystem-fault tests, 33 other live integration tests, one real evidence-database backup/restore recovery drill, one real WAL-retention exhaustion drill, and one real primary-promotion drill: **165 successful test executions total** (55 per version). The backup/restore drill uses the matching PostgreSQL image's `pg_dump` custom format and `pg_restore`, drops the original disposable evidence database after creating the dump, restores into a fresh database, reconnects with the restricted writer role, checks the two-snapshot chain/anchor/latest receipt, restores an intentionally stale local generation-zero checkpoint to the exact generation-one state, and verifies the retry returns the identical signed receipt value without duplicating the archive row. This validates database-level backup/restore and anchored recovery on the same test cluster, not independent-host/off-site backups, point-in-time recovery, credential/key backup, or disaster recovery across a lost PostgreSQL cluster. The separate retention drill proves that WAL-retention exhaustion is detected as an unrecoverable slot loss and fails closed without silently recreating the slot or changing durable state. The new two-node drill hard-kills the source primary and promotes the physical standby while a third, separately running evidence PostgreSQL container remains live and outside the source physical replication stream. The failover observer uses the normal separate-server guard (no same-server test override). PostgreSQL 17 and 18 both reported `logical_continuity_verified` with a persistent, synchronized, non-invalidated logical failover slot, recovered the same signed checkpoint/receipt from the still-live evidence server, replayed the idempotent call, and recorded a new receipt on the promoted primary; PostgreSQL 16 reported `promoted_but_observer_failed_closed` and proved no slot recreation or checkpoint mutation. The process-exit cases are genuine subprocess terminations, not mocked exceptions. Ordered-drain tests prove persistent-slot observations issue one receipt per earliest committed XID, leave subsequent committed XIDs available, enforce dispatch/commit order, and acknowledge exactly to each receipted commit LSN. An uncommitted source transaction is not receipted or acknowledged. The temporary one-shot observer still rejects multiple XIDs in its consumed window. This is targeted crash/concurrency/recovery and two-node failover coverage, not a complete fault matrix or production HA certification. Remaining work includes broader process-kill coverage, a caller-side ordered dispatch/result queue for concurrent committers, independent-host/off-site backup and point-in-time recovery drills, fencing/partition/loss-of-primary recovery exercises, and broader restore-failure injection. The test suite must continue asserting that no unsigned receipt is emitted, no slot acknowledgement is ahead of durable evidence, retries are idempotent, and ambiguous states fail closed.

### 5. Operational runbook and telemetry

The operator procedure is documented in [GHOSTCAP v1.5 PostgreSQL operations and recovery runbook](GHOSTCAP_POSTGRES_PGOUTPUT_V15_OPERATIONS_RUNBOOK.md). It covers controlled startup, read-only health monitoring, evidence-store inspection, low WAL headroom, lost/missing slots, primary failover, evidence-database outages/restores, checkpoint rollback, signing-key loss, anchor mismatch and prohibited shortcuts.

The runbook intentionally does not invent universal alert thresholds. Production deployment must set them from its write rate, catch-up capacity, storage budget and incident-response objectives. Dashboards and paging integrations for slot health, time since successful observation, oldest unarchived receipt, anchor agreement, archive failures, queue depth/oldest pending XID and lock contention remain operator/deployment work.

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
- Selected local-filesystem and live PostgreSQL fault-injection tests pass across PostgreSQL 16/17/18; two real process-exit boundaries, same-call two-process serialization, ordered per-XID draining, a real WAL-retention exhaustion/lost-slot drill, a same-cluster evidence `pg_dump`/`pg_restore` recovery drill, and a real two-node primary-kill/standby-promotion drill are covered. PG17/18 demonstrate persistent synchronized logical-slot continuity; PG16 demonstrates fail-closed behavior without native slot sync. Independent-host/off-site backup, point-in-time recovery, broader process-kill/multi-boundary coverage, fencing/partition recovery, and production HA certification remain gates.
- Rollback test restores an older validly signed checkpoint and proves anchored mode restores the latest externally anchored state.
- Archive idempotency/conflict and interrupted-acknowledgement recovery tests pass.
- A dropped-slot test proves the observer fails closed and does not recreate the slot.
- The operations runbook documents manual WAL-loss, failover, evidence-store restore, checkpoint, anchor and key-loss procedures.
- Documentation clearly labels single-host mode as not rollback-resistant and documents the independent anchor's failure modes.
- Security review verifies anchor credentials and administration are separate from checkpoint-host control.
- No claim of production readiness, independent certification or HA support is made until those gates pass.

## Implementation sequencing and remaining work

1. Read-only WAL health inspection and deterministic evaluator tests: implemented.
2. External PostgreSQL anchor and append-only receipt archive adapter: implemented.
3. Receipt/checkpoint/anchor atomic transaction and local rollback recovery: implemented and previously passed the PostgreSQL 16/17/18 single-primary integration matrix.
4. Selected filesystem and live database fault-injection coverage: added and passed in the PostgreSQL 16/17/18 matrix. Real process exits at the post-evidence-commit and pre-atomic-replace boundaries, plus concurrent same-call observer serialization, are covered. The complete process-kill and multi-boundary fault matrix is not yet complete.
5. PostgreSQL WAL-loss, failover, anchor outage and restore runbook: added. Same-cluster evidence-database dump/restore passes on PostgreSQL 16/17/18. A real hard-primary-kill/standby-promotion drill passes on PostgreSQL 17/18 with persistent logical failover-slot continuity; PostgreSQL 16 correctly fails closed. Independent-host/off-site recovery, point-in-time recovery, fencing/partition drills, deployment dashboards, paging and DBA approval remain outstanding.
6. Independent security review, multi-primary/HA validation, backup independence assessment and organizational trust-boundary review: not yet complete.

The v1.5 branch is not production-ready. The tested two-node promotion scenario is a bounded CI exercise, not production HA certification or an automatic failover controller. It does not prove multi-standby behavior, fencing, split-brain prevention, network-partition recovery, organizational independence, independent certification, or end-to-end coverage under every failure mode.
