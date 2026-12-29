# GHOSTCAP v1.5 — PostgreSQL pgoutput operations and recovery runbook

**Status:** operational procedure for the v1.5 reference implementation. It is not a disaster-recovery certification or an HA guarantee.  
**Applies to:** one PostgreSQL source database, one serialized observer, a local signed checkpoint, and (when enabled) a separately administered PostgreSQL evidence database.  
**Evidence invariant:** never advance a logical slot past the highest WAL position covered by durable signed evidence. Never reset an evidence anchor to make a failed deployment appear healthy.

## 1. Operating boundaries

The v1.5 observer has two operating modes:

- **Local-checkpoint mode:** the checkpoint is signed and atomically replaced on one host. It is crash-resumable for the tested checkpoint/slot boundary, but it is not rollback-resistant. A valid old signed file can still be replayed.
- **Anchored mode:** the observer stores each receipt, a signed checkpoint snapshot, and a monotonic anchor-head update in one transaction on an external PostgreSQL evidence database. It then fsyncs the local checkpoint and acknowledges the source logical slot.

Anchored mode requires all of the following:

1. The evidence PostgreSQL server is separate from the source PostgreSQL server.
2. Evidence database administration, credentials, backups, and retention are controlled separately from the source/observer host.
3. The runtime evidence role is a non-superuser, does not own the evidence schema/tables, and has only the grants from `001_pgoutput_evidence_store_v15.sql` plus the read-only leadership grant from `002_pgoutput_leadership_authorization_v16.sql`.
4. The signing key is available, owner-only, backed up through an approved key-management process, and not stored in the repository.
5. There is only one active observer for a given checkpoint/slot. The local lock serializes processes sharing the same checkpoint path; it is not a distributed lock across different hosts.
6. Persistent-slot observations drain one committed XID at a time from the WAL peek, in PostgreSQL commit order. Multiple source transactions may already be committed in one peek window: each `observer.observe(dispatch, result)` processes only the earliest complete XID, durably records its receipt, and acknowledges exactly that transaction's commit LSN. Later XIDs remain on the slot for subsequent calls. The caller must submit dispatch/result pairs in that same commit order. An out-of-order call fails closed without changing the checkpoint or acknowledging the slot; retry it after the earlier XID has been observed. The local checkpoint lock serializes observers sharing one checkpoint path, but does not order application commits or coordinate different hosts. The temporary one-shot streaming observer retains its strict whole-window single-XID behavior. The external evidence anchor also serializes competing generation-N+1 transitions with a database row lock and compare-and-swap: the CI concurrency test starts two divergent, correctly signed proposals from the same generation and verifies that exactly one wins, the losing proposal leaves no archive/snapshot row, and the source slot cursor remains unacknowledged. This is a transition-integrity guard, not a distributed leader lease or a source-database fencing mechanism. A stale primary that reloads the newest anchor may still attempt a later transition unless infrastructure has fenced it.

The DSN address/port comparison is a guardrail, not proof of independent control. A proxy, pooler, DNS alias, shared administrator, shared backup account, or shared host can undermine the intended separation. Production owners must review the actual infrastructure and trust boundaries.

**Failover assurance boundary:** CI now exercises one bounded, disposable two-node primary/standby promotion path. PostgreSQL 17/18 prove logical-slot continuity only when the standby slot is `failover=true`, `synced=true`, `temporary=false`, not invalidated, and WAL-valid before promotion. PostgreSQL 16 performs the physical promotion but correctly fails closed because that native logical failover-slot synchronization path is unavailable. This does not turn the observer into a failover controller and is not a production HA guarantee. Production orchestration, fencing/split-brain prevention, DNS/connection switching, WAL-loss reconstruction, key-loss recovery, evidence-database disaster recovery, and multi-observer active/active operation remain outside the automatic recovery contract. Persistent-slot ordered draining is sequential per `observe()` call, not an automatic background worker or a multi-XID batch receipt.

## 2. Provisioning and controlled startup

### Evidence database

Provision the evidence database on a separately administered PostgreSQL server. Create a dedicated writer login, grant it CONNECT to the evidence database, then apply:

integrations/source_observer/sql/001_pgoutput_evidence_store_v15.sql

as the evidence database administrator, then apply:

integrations/source_observer/sql/002_pgoutput_leadership_authorization_v16.sql

The administrator must remain the owner of the schema and evidence tables. The application writer must not receive schema CREATE, mutation privileges on snapshots or receipts, or ownership. The leadership authorization table is controlled separately from the runtime evidence writer.

Create a dedicated control-plane login (not the runtime writer and not the source application role), then grant it only the authorization-table privileges required to issue and rotate grants:

~~~sql
CREATE ROLE ghostcap_leadership_controller LOGIN NOSUPERUSER NOCREATEDB
    NOCREATEROLE NOREPLICATION;
GRANT CONNECT ON DATABASE <evidence_database> TO ghostcap_leadership_controller;
GRANT USAGE ON SCHEMA ghostcap_evidence TO ghostcap_leadership_controller;
GRANT SELECT, INSERT, UPDATE
    ON ghostcap_evidence.leadership_authorizations
    TO ghostcap_leadership_controller;
REVOKE DELETE, TRUNCATE
    ON ghostcap_evidence.leadership_authorizations
    FROM ghostcap_leadership_controller;
~~~

Generate a fresh random token for each leadership epoch. Keep the plaintext token only in the authorized leader's secret store; store only its SHA-256 hash in the evidence database:

~~~python
import hashlib
import secrets

token = secrets.token_urlsafe(48)
print("LEADERSHIP_TOKEN=" + token)
print("TOKEN_SHA256=" + hashlib.sha256(token.encode()).hexdigest())
~~~

For the initial source identity, the control-plane operator inserts epoch 1:

~~~sql
INSERT INTO ghostcap_evidence.leadership_authorizations
    (source_system_id, leadership_epoch, leader_id, token_sha256, expires_at, updated_utc)
VALUES
    ('<source_system_id>', 1, '<leader_id>', '<token_sha256>',
     clock_timestamp() + interval '15 minutes', clock_timestamp()::text);
~~~

The evidence database clock enforces expiry. The control-plane migration installs the lock function and grants its EXECUTE permission to the runtime writer while preserving SELECT-only table access. Never reuse a leadership token across epochs. The leadership controller must maintain an audit record of approvals and rotations outside the runtime writer's control.

Keep the evidence DSN in a secret manager or protected environment variable:

text
GHOSTCAP_PGOUTPUT_EVIDENCE_DSN=<writer-role connection string>

Do not commit connection strings, passwords, private signing keys, leadership tokens, or backup credentials.

### Leadership authorization and epoch handoff

Leadership fencing is an explicit mode. Enable it by passing all three values to the durable observer:

~~~python
observer = DurablePostgresPgoutputObserver(
    observer_dsn,
    schema,
    publication_name,
    signing_key_file,
    checkpoint_file,
    slot_name,
    evidence_dsn=evidence_dsn,
    leadership_epoch=1,
    leader_id="primary-a",
    leadership_token=token_from_secret_store,
)
~~~

The epoch, leader ID and token must be supplied together. Before normal initialization or observation, the runtime checks the current grant against the external evidence database. Every receipt transition rechecks the same grant while holding a shared row lock on the authorization row; an epoch rotation waits for any already-authorized transition to finish. The transition stores the epoch and leader ID in the signed checkpoint snapshot, anchor head and corresponding receipt-archive row. The runtime writer can read this table but cannot insert, update or delete authorizations. The row lock is taken by `lock_leadership_authorization(...)`, a narrowly scoped `SECURITY DEFINER` function owned by the evidence authorization-table owner, with `search_path` fixed to `pg_catalog`. The runtime role receives EXECUTE on this function but remains SELECT-only on the authorization table; the function is not executable by PUBLIC. A commit-time check revalidates the token and expiry before moving the anchor head.

To hand leadership from epoch 1 to epoch 2, first fence the former primary using the infrastructure procedure below. Then the control-plane operator rotates the grant using a compare-and-swap update:

~~~sql
UPDATE ghostcap_evidence.leadership_authorizations
SET leadership_epoch = 2,
    leader_id = '<new_leader_id>',
    token_sha256 = '<new_token_sha256>',
    expires_at = clock_timestamp() + interval '15 minutes',
    updated_utc = clock_timestamp()::text
WHERE source_system_id = '<source_system_id>'
  AND leadership_epoch = 1;
~~~

Require exactly one updated row. The migration trigger rejects an epoch that does not strictly increase and rejects reuse of the previous token hash. Start the new observer with leadership_epoch=2, the new leader ID and the new token. It recovers the existing signed checkpoint and slot; the next successful receipt advances the anchor's leadership epoch. The prior leader's epoch/token is rejected before local checkpoint recovery or slot acknowledgement.

This check protects the evidence boundary, not the source database write path. A former primary may still accept writes until it is physically or logically fenced by the deployment's independent HA control plane. Do not promote or reopen source-effect traffic merely because the evidence store now authorizes a higher epoch. A preflight check is not a distributed transaction or a source-side write fence. If an old leader's source transaction committed but its receipt was rejected, preserve its exact dispatch/result and reconcile it under the reviewed failover procedure.

Anchored deployments that omit the three leadership parameters remain in compatibility mode and do not get stale-epoch rejection. Production deployments that require leader fencing must provision the control-plane row and enable this mode on every observer.

### First-time initialization

Run the observer initialization before accepting source-effect operations:

```python
observer.initialize(bootstrap_evidence_anchor=True)
```

The explicit flag is required only for first-time provisioning or the approved one-time migration of an existing v1.4 local checkpoint into a new external anchor. Confirm that the evidence anchor has generation zero and that the source logical slot matches the returned slot name.

### Normal restart

After the anchor exists, restart with:

```python
observer.initialize()
```

Do not keep passing the bootstrap flag as a general recovery shortcut. If the external anchor has disappeared after it was established, initialization must fail closed. Do not create a replacement anchor or reset its generation.

### Startup checklist

- Confirm source database, schema, publication, source identity and slot name against the deployment record.
- Confirm the evidence DSN reaches the separately administered evidence server.
- Confirm the evidence writer grants and non-ownership using the deployment migration and runtime permission checks.
- Confirm the signing key is the expected key and has not been regenerated.
- Confirm one observer process owns the checkpoint path and slot.
- Run `observer.initialize()` for normal recovery.
- Run `observer.inspect_wal_health(min_safe_wal_bytes=<operator-set threshold>)` and retain the full report.
- Do not enable source-effect traffic until initialization and the agreed health policy pass.

## 3. Routine monitoring

Run a read-only health inspection on a regular operator-defined cadence and before/after deployments or planned database maintenance:

```python
report = observer.inspect_wal_health(
    min_safe_wal_bytes=YOUR_APPROVED_LOW_WATER_BYTES
)
```

The threshold is an operator policy, not a universal number. Choose it using write volume, catch-up capacity, WAL storage capacity, backup/replication behavior, and the organization's incident response objectives.

Track and alert on:

| Signal | Interpretation / response |
|---|---|
| `status = failed` | Stop new source-effect operations and investigate the named identity, slot, WAL or cursor failure. |
| `status = critical` | Treat as an urgent WAL-retention incident; involve the DBA and resolve the underlying cause without dropping or skipping the slot. |
| `status = warning` | Review the warning and recovery requirement; do not ignore a growing checkpoint/slot gap. |
| `wal_status` | `lost` is an evidence gap; `unreserved` is critical; `extended` is reported as a warning by the evaluator. |
| `safe_wal_size_bytes` | Remaining WAL headroom reported by PostgreSQL when that column is supported. A missing metric is not zero. |
| `retained_wal_bytes` | Current WAL LSN minus the slot restart LSN; use it as a trend, not as a host disk-space measurement. |
| Checkpoint generation/digest | Compare with the external anchor head and latest signed snapshot. A mismatch is a stop condition. |
| Latest receipt/archive | Compare source identity, call ID, receipt digest, dispatch/result digests, commit LSN, watermark and generation. |
| Observer last-success time | Alert when it exceeds the locally approved service objective. |

The health method is read-only. It does not create, drop, recreate, or advance a slot. Its WAL-retention report is not a substitute for host-level disk, archive, replica, or backup monitoring.

### Evidence database read-only checks

Run the following as the evidence database administrator or an authorized read-only auditor, substituting the actual schema and source identity:

```sql
SELECT source_system_id, database_name, slot_name, generation,
       checkpoint_digest, acknowledged_lsn, watermark_lsn,
       last_call_id, receipt_digest, updated_utc
FROM ghostcap_evidence.checkpoint_anchor_heads;

SELECT source_system_id, generation, previous_checkpoint_digest,
       checkpoint_digest
FROM ghostcap_evidence.checkpoint_snapshots
ORDER BY source_system_id, generation;

SELECT source_system_id, call_id, dispatch_sha256,
       tool_result_sha256, receipt_sha256, commit_lsn,
       watermark_lsn, checkpoint_generation
FROM ghostcap_evidence.receipt_archive
ORDER BY source_system_id, checkpoint_generation;
```

For the source database, inspect the slot without changing it:

```sql
SELECT slot_name, plugin, slot_type, database, temporary, active,
       restart_lsn, confirmed_flush_lsn, wal_status, safe_wal_size
FROM pg_catalog.pg_replication_slots
WHERE slot_name = '<configured_slot_name>';
```

On PostgreSQL versions that do not expose `safe_wal_size`, omit that column from the manual query. Never update PostgreSQL catalog tables directly.

## 4. Incident response — universal first actions

For any unexpected status, anchor mismatch, slot change, failover, or evidence database outage:

1. Stop admitting new source-effect operations through this observer. Do not assume a committed source write has a signed receipt until the observe call returns successfully.
2. Preserve the source database, evidence database, local checkpoint, signing key, logs, deployment configuration and relevant backups. Make forensic copies without overwriting the originals.
3. Record UTC time, current primary identity, PostgreSQL version, database/source identity, slot name, checkpoint generation/digest, anchor generation/digest, latest call ID and current WAL/slot LSNs.
4. Capture the read-only WAL-health report and the evidence-store rows before attempting recovery.
5. Do not drop/recreate the slot, advance an LSN manually, reset the anchor, generate a replacement signing key, or edit checkpoint JSON to bypass a failed check.
6. Assign one incident owner and one DBA/evidence-store owner. Keep the observer stopped until the relevant procedure below has been approved.

A failed observer call after the source transaction committed means the business/source transaction may already exist while its receipt is not yet durable. Preserve the exact original dispatch and tool-result payload if available. Do not invent a replacement call ID or alter the result to force an observation.

## 5. Incident procedures

### A. Low WAL headroom or `wal_status = unreserved`

1. Treat the report as critical and notify the source DBA immediately.
2. Check `restart_lsn`, `confirmed_flush_lsn`, current WAL LSN, `safe_wal_size`, `max_slot_wal_keep_size`, source write rate, disk headroom, replica/archive health, and observer progress.
3. Determine whether the observer is healthy and can catch up. If it is healthy, prioritize restoring its ability to process the existing slot safely. Do not create a second consumer for the same slot.
4. If storage exhaustion is imminent, the DBA must decide how to protect database availability while preserving evidence. Pausing the observer does not release retained WAL and can make the retention gap larger.
5. Do not drop the slot or move its cursor to free disk. That would discard the evidence stream.
6. Re-run the health check after the DBA-approved remediation and retain both before/after reports.

### B. `wal_status = lost`, missing slot, or slot identity mismatch

Treat this as a possible permanent gap in the logical evidence stream.

The CI suite now includes a real WAL-retention exhaustion drill on an isolated PostgreSQL 16/17/18 server. It configures `max_slot_wal_keep_size=1MB`, generates more than 32 MiB of WAL in a separate database on the same cluster, and forces a checkpoint. The test confirms PostgreSQL marks the slot `lost`, the health report returns `status=failed` with `wal_status_lost`, normal initialization fails closed, and neither the lost slot nor the signed checkpoint is rewritten. This demonstrates detection and preservation at that failure boundary; it does not provide an automatic continuity-preserving rebaseline or recovery after WAL loss.

1. Stop the observer and source-effect operations that depend on its receipts.
2. Preserve the external anchor, all checkpoint snapshots, the full receipt archive, source logs and backups.
3. Compare the latest anchor and snapshot chain with the local checkpoint. Record the highest acknowledged LSN and signed watermark. Do not lower either value.
4. Ask the DBA to determine whether the slot is truly lost, was removed, belongs to another database/primary, or is merely being inspected on the wrong server.
5. Do not silently recreate a slot with the same name. A newly created slot starts at a new position and cannot prove the missing WAL interval.
6. The current implementation does not provide an automatic continuity-preserving rebaseline after slot loss. Resumption requires a separately reviewed evidence-gap procedure and a new, explicitly identified lineage or migration design. Keep the prior anchor and receipts immutable.

### C. Primary restart, promotion, failover, or restore

The CI suite now performs a real two-node source exercise plus a third, separate evidence PostgreSQL instance on disposable PostgreSQL 16/17/18 containers. The physical standby streams from the source primary; the evidence database is not part of that physical replication stream. The failover test creates the anchor on the separate evidence instance and uses the normal source/evidence server-separation guard (not the same-server CI override). It creates a failover-enabled logical slot on the source primary, consumes two source transactions through signed receipts, hard-kills the source primary container, and promotes the standby with `pg_promote(false)`. The evidence server remains running at its original DSN through the promotion. Before promotion, the test waits for the standby WAL replay position to reach the source primary and checks the synchronized slot state.

For PostgreSQL 17/18, the test also establishes a temporary logical catalog-pin slot on the standby so `hot_standby_feedback` protects the standby's required `catalog_xmin` while the primary slot is synchronized. It requires the standby copy to be `failover=true`, `synced=true`, `temporary=false`, `invalidation_reason IS NULL`, and WAL-valid (`reserved` or `extended`). After promotion, it verifies that the slot remains persistent and logical, normal anchored initialization reconnects to the still-live independent evidence database and recovers the exact generation-two signed checkpoint and receipt, a retry returns the same receipt, and a new source transaction on the promoted primary gets a new signed receipt and archive generation in that same evidence database. Both PG17 and PG18 reported `logical_continuity_verified`. This proves separation between the source failover pair and the evidence PostgreSQL instance in the CI topology; it does not prove separate physical hosts, operators, credentials, backup targets, or organizational control.

PostgreSQL 16 runs the physical promotion but has no native synchronized logical failover-slot continuity in this harness. The observer is expected to fail closed, leave the signed checkpoint unchanged, and not create a replacement slot. The test reports `promoted_but_observer_failed_closed`.

These are focused single-standby CI exercises. The suite now also performs an explicit stale-primary rejoin hazard drill: after standby promotion it restarts the former primary, disconnects that stale primary from the HA Docker network, and confirms that both the stale primary and promoted primary remain writable and can accept different values for the same probe table. CI then kills the stale primary to contain the test. This is intentionally a demonstration of the missing infrastructure fence, not a claim that GHOSTCAP prevents split brain.

A separate evidence-anchor concurrency test races two divergent generation-N+1 proposals from the same generation-N digest. The evidence database admits one transition and rejects the other at compare-and-swap; the rejected transition leaves no receipt or snapshot row, and the observer's source slot remains unacknowledged. This prevents two simultaneous proposals from forking the same anchor generation. It does not stop a stale primary from accepting application writes, and it does not prevent that primary from attempting a later transition after reloading the winning anchor. The anchor is not a primary-election protocol, quorum, lease, fencing token, or substitute for storage/network isolation.

These tests do not validate production quorum selection, a production fencing agent, automatic leader election, DNS/client routing changes, synchronous durability guarantees, or multi-standby operations.

1. **Fence the former primary before promoting or resuming writes.** Use the deployment's independent fencing mechanism (for example, confirmed cloud-instance termination or approved STONITH) and verify that the old primary cannot accept client writes or rejoin the service network. A routing change or a failed health check alone is not fencing. If the old primary cannot be positively fenced, do not promote the standby for write service.
2. Keep the observer paused while the DBA establishes which server is authoritative.
3. Confirm the new primary's database identity, source metadata, publication definition, logical slot identity/state, WAL retention and replication-slot synchronization. For a PostgreSQL 17+ synchronized logical failover slot, require `failover=true`, `synced=true`, `temporary=false`, `invalidation_reason IS NULL`, and a valid `wal_status`; also verify the slot cursor and source identity. Do not infer slot continuity solely from matching hostnames or database names.
4. Compare the new primary's slot cursor with the externally anchored acknowledged LSN and signed watermark.
5. If the slot is missing, lost, behind in an unexplained way, ahead of the signed watermark, or attached to a different source identity, stop. Treat it using procedure B or E as appropriate.
6. Resume only after a reviewed failover procedure demonstrates that the exact source lineage and required WAL interval remain available.
7. The v1.5 matrix tests a single hard-primary-kill/standby-promotion case on PostgreSQL 17/18 and a fail-closed promotion case on PostgreSQL 16. This is not transparent failover orchestration or production logical-slot HA certification. The additional stale-primary rejoin drill confirms that PostgreSQL alone does not fence the former primary; the CI test manually kills it after proving the hazard. The concurrent-anchor test validates one-winner CAS behavior for two simultaneous transitions from the same predecessor, but is not a replacement for an external fencing/lease design.

### D. Evidence database unavailable or anchor transaction fails

1. Stop new source-effect operations that require receipts. The observer must fail before advancing the logical slot when the external evidence transaction cannot complete.
2. Preserve the exact dispatch and tool result for any source transaction that already committed but has not yet received a returned receipt.
3. Restore the evidence database through its approved availability/backup process. Do not initialize a replacement evidence database from only the local checkpoint.
4. Verify that the anchor head, signed snapshot history and receipt archive are mutually consistent before restarting.
5. Retry the exact same call ID, dispatch and tool result only after the evidence store is healthy. The transaction protocol is designed to recover the case where the remote commit succeeded but the process did not write the local checkpoint.
6. If the evidence database was restored to an older point than the source/checkpoint state, stop for a coordinated recovery review. Do not reset the source checkpoint or anchor to the older point.

### E. Anchor/checkpoint/archive mismatch or broken snapshot chain

1. Stop the observer and preserve copies of all artifacts.
2. Record the first generation and digest that disagree, plus the associated call ID and archive row.
3. Verify that the expected signing key is in use and that the evidence database was not restored to a different recovery point.
4. Do not delete an archive row, edit a snapshot, change an anchor-head digest, or rerun bootstrap.
5. Require an independent reviewer to reconcile the source WAL, signed snapshot chain, archive and database restore history. Any approved correction must be additive and preserve the original records.

### F. Local checkpoint missing, stale, corrupt, or rolled back

**Anchored mode:**

1. Confirm the external evidence database is available and points to the expected source/slot.
2. Restore the expected signing key.
3. Preserve the current local file before any recovery attempt.
4. Run normal `observer.initialize()` without the bootstrap flag. The observer verifies the external chain and can restore a missing or stale local checkpoint from the latest anchored signed snapshot.
5. If the checkpoint signature, predecessor chain, archive or anchor head does not verify, stop and use procedure E.

A stale but valid checkpoint is not permission to roll the anchor backward. A corrupt or arbitrary checkpoint must not be hand-edited.

**Local-checkpoint-only mode:** there is no external source of freshness. Restoring a backup may restore an older validly signed state. Treat the recovery as a potential evidence gap and do not claim rollback resistance.

### G. Signing key missing, changed, or suspected compromised

1. Stop the observer. Do not generate a new key and reuse the old checkpoint/anchor lineage.
2. Preserve the old key file, public-key identity, checkpoint, external snapshots and archive under incident controls.
3. Restore the exact expected key from the approved key backup if its integrity can be established.
4. If the key is compromised or permanently lost, the existing signature chain cannot be safely continued by simply swapping keys. Require an independently reviewed key-rotation and evidence-lineage migration plan.
5. Preserve old signatures and receipts; do not re-sign old data and present it as original evidence.

### H. Evidence archive or anchor backup restore

The CI suite exercises one concrete database-level recovery path on PostgreSQL 16/17/18. It creates a signed generation-one checkpoint and receipt, creates a custom-format backup with the PostgreSQL image's `pg_dump`, drops the original disposable evidence database, restores the dump into a fresh database with `pg_restore`, and reconnects through the restricted evidence-writer role. It verifies the restored anchor head, both signed snapshot generations and the receipt archive, then replaces the local checkpoint with a stale but valid generation-zero copy and confirms normal initialization recovers the exact generation-one state. Retrying the same dispatch/result must return the original receipt without adding a duplicate archive row.

This is a same-cluster CI exercise. It does not establish independent-host or off-site backup survival, point-in-time recovery, backup encryption/key management, preservation of cluster-global roles/credentials, or recovery after loss of the PostgreSQL cluster. Production backup procedures must test those separately.

1. Restore the evidence database using the approved recovery point and preserve the restore metadata.
2. Check that every generation from the trusted starting point to the anchor head exists in order, each predecessor digest matches, and every snapshot signature verifies.
3. Check that the head's latest call ID and receipt digest correspond to the receipt archive row and checkpoint payload.
4. Compare the evidence acknowledged LSN/watermark with the source slot and local checkpoint.
5. If the evidence restore is behind the source/anchor, do not accept new writes or reset the anchor. Coordinate a source/evidence restore-point reconciliation with the DBA and evidence owner.

### I. Multiple distinct source transactions overlap one observation window

The durable persistent-slot observer now peeks the WAL and decodes only the first complete committed XID in the returned window. It signs a receipt whose source watermark is that transaction's commit LSN, commits the external archive/anchor and local checkpoint, then requires PostgreSQL to acknowledge exactly that LSN. Later committed XIDs are not consumed or included in the earlier receipt; they remain available for subsequent observe() calls. The integration test commits two source transactions before observing either, verifies that an out-of-order dispatch is rejected without checkpoint/slot changes, then receipts both in commit order and checks the slot boundary and archive generations after each call.

1. Preserve the exact dispatch and tool-result payload for every committed source transaction and determine their PostgreSQL commit order.
2. Call observe(dispatch, result) for the earliest not-yet-receipted committed XID first. Each successful call durably records one receipt and acknowledges only through its commit LSN.
3. If a later call is supplied out of order, expect a call-context identity mismatch. The observer must fail before changing the checkpoint or acknowledging the slot; retry that call after the earlier XID has been processed.
4. An uncommitted source transaction is not emitted by logical decoding. A call attempted before commit returns no committed transaction and must not produce a receipt or advance the slot. Retry only after its source transaction commits.
5. After each successful observation, verify the checkpoint/anchor generation, receipt archive record, and slot cursor before proceeding to the next pending call.
6. Do not manually advance the slot, skip an LSN range, drop/recreate the slot, or rewrite evidence. Temporary one-shot streaming mode still requires exactly one XID in its consumed window; ordered draining applies to the durable persistent-slot observer only.

## 6. Recovery completion checklist

Before returning to service, record affirmative answers for all applicable items:

- [ ] Correct source database, source identity, schema, publication and slot confirmed.
- [ ] Evidence database is available and under its separate administration boundary.
- [ ] Expected signing key restored and verified.
- [ ] Snapshot generations are contiguous and signatures/digests/predecessors verify.
- [ ] Anchor head matches the latest snapshot and latest receipt archive row.
- [ ] Local checkpoint matches the trusted snapshot or has been restored by normal anchored initialization.
- [ ] Slot exists, is logical/pgoutput, is inactive when inspected, is not lost, and its cursor does not exceed the signed watermark.
- [ ] WAL headroom and host disk/archive/replica status meet the operator's approved thresholds.
- [ ] The exact pending dispatch/result is available for any already-committed but not-yet-observed source transaction.
- [ ] A second operator reviewed the recovery record and approved resumption.

Keep the incident timeline, SQL results, health reports, selected backup identifiers, generation/digest values, and operator approvals with the evidence record.

## 7. Explicit prohibited shortcuts

Never use these actions as generic recovery:

- `pg_drop_replication_slot` followed by recreation under the same evidence lineage;
- manually changing `confirmed_flush_lsn`, setting a slot cursor, skipping WAL, or editing PostgreSQL system catalogs;
- deleting or rewriting receipt archive/snapshot history;
- lowering checkpoint generation, digest, acknowledged LSN or watermark;
- rerunning `initialize(bootstrap_evidence_anchor=True)` to override a missing established anchor;
- swapping the signing key without a reviewed lineage migration;
- describing a lost WAL interval as successfully observed;
- resuming source-effect traffic while the anchor/archive integrity is uncertain.

## 8. Version and assurance statement

The branch's PostgreSQL 16/17/18 CI matrix validates the covered single-primary and selected two-node failover scenarios. It also demonstrates the stale-primary split-brain hazard after a network-isolated old primary rejoins, and validates concurrent evidence-anchor compare-and-swap rejection for competing transitions. The suite includes real subprocess exits after the external evidence transaction commits and immediately before local atomic checkpoint replacement, two processes racing to observe the same call through a shared checkpoint lock, ordered per-XID WAL draining, an isolated real WAL-retention exhaustion drill, a real same-cluster evidence database backup/restore drill, and a hard-primary-kill/standby-promotion exercise. On PostgreSQL 17/18, the promoted standby retained a persistent synchronized logical failover slot; anchored initialization recovered the exact signed checkpoint and receipt, retry was idempotent, and a new transaction was receipted on the promoted primary. On PostgreSQL 16, the physical promotion occurred but the observer failed closed without recreating a slot or altering signed evidence. These tests validate selected failure boundaries; they do not prove production HA, fencing or split-brain prevention, network-partition recovery, orchestration, organizational separation, backup independence, host-level durability under every storage failure, all process-kill boundaries, or independent security certification.

Operators must validate this runbook against their actual PostgreSQL topology, WAL settings, backup/restore design, secret management, data-retention rules and incident-response policy before production use.
