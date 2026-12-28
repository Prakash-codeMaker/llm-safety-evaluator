# GHOSTCAP PostgreSQL pgoutput observer: durable checkpoints v1.4.0

**Status:** draft reference extension to the v1.3 binary pgoutput observer.  
**Purpose:** make a single serialized source-call observation recoverable across observer-process restarts.  
**Not:** a production CDC service, a multi-host checkpoint database, a failover guarantee, or independent audit certification.

## What changed

v1.3 opened a temporary logical replication slot per observation. PostgreSQL drops temporary slots when the session ends, so the slot itself could not support restart recovery. v1.4 adds an explicitly named persistent pgoutput slot and a signed, owner-only local checkpoint file.

The durable path uses this ordering:

1. The initialize() method creates the persistent slot and saves its initial LSN before the application transaction is allowed to execute.
2. The application commits its business DML and call-context marker in one transaction.
3. The observe(dispatch, tool_result) method reads with pg_logical_slot_peek_binary_changes, which does not consume the WAL.
4. The observer decodes and validates the closed transaction, signs the existing source-effect receipt, then atomically writes and fsyncs a signed checkpoint containing the receipt and target commit LSN.
5. Only after the checkpoint is durable does it call pg_replication_slot_advance.
6. A retry with the same call ID, dispatch digest and result digest returns the exact stored receipt. If the slot is behind its durable checkpoint after a process/database restart, the observer advances it to the stored target and returns the receipt without decoding/signing a duplicate.

The local checkpoint is signed with the observer's Ed25519 key and uses atomic replacement, file fsync, directory fsync, owner-only file permissions, a process lock and a PostgreSQL advisory lock. A mismatched, unsigned, corrupted or unsafe checkpoint fails closed.

## Example lifecycle

The slot must be created before the source transaction:

~~~python
from integrations.source_observer.postgres_pgoutput_checkpoint import (
    DurablePostgresPgoutputObserver,
)

observer = DurablePostgresPgoutputObserver(
    observer_dsn=source.observer_dsn,
    schema=source.schema,
    publication_name=source.publication_name,
    signing_key_file="./postgres-source-observer-ed25519.pem",
    checkpoint_file="./private-state/postgres-observer.json",
    slot_name="gcap_orders_observer",
)

# Must complete successfully before the tool/source transaction begins.
observer.initialize()

with begin_postgres_source_transaction(source.app_dsn, source.schema, dispatch) as tx:
    tx.upsert_order("ORD-001", updated_order)
    tx.complete(tool_result)

# Persist receipt first, then acknowledge the persistent WAL slot.
receipt = observer.observe(dispatch, tool_result)

# Safe to retry after an uncertain process exit:
same_receipt = observer.observe(dispatch, tool_result)
assert same_receipt == receipt
~~~

For a no-op tool call, the source transaction must still commit the matching call-context marker. The same single-writer rule applies.

## Recovery and safety rules

- The checkpoint file stores only the most recent call/receipt. Archive every returned receipt to the separately administered evidence store before pruning or replacing application state.
- Reusing a call ID with a different dispatch or result is rejected.
- A checkpoint from another database name, source identity, schema, publication, slot, observer version or signing key is rejected.
- A missing slot with an existing checkpoint is rejected. An existing slot with no checkpoint is treated as an orphan and requires explicit administrator investigation; the observer does not guess an initial cursor.
- The observer refuses a slot that is active elsewhere, uses a different output plugin/database, is temporary, or reports an unreserved or lost WAL status.
- PostgreSQL advisory locking serializes users of the same named slot. The checkpoint-file lock also serializes processes sharing that same local checkpoint path.
- The checkpoint directory must be owner-owned and mode 0700; the checkpoint and lock files must be owner-owned and mode 0600 on POSIX systems.
- Keep the checkpoint file and signing key on durable storage. Loss of the checkpoint file or key requires a controlled recovery; do not create a replacement slot under the same name and assume continuity.
- The state file is a recovery mechanism, not an independent audit archive. Anyone controlling the observer private key and checkpoint host can forge or replace local state.

## Operational limits

Persistent logical slots retain WAL until the consumer acknowledges it. A stopped observer can therefore consume disk space and can eventually lose its slot if the configured WAL-retention limit is exceeded. Monitor pg_replication_slots.restart_lsn, confirmed_flush_lsn, wal_status, safe_wal_size where available, and database WAL volume. Alert and stop source writes before the slot becomes invalidated. Do not automatically drop a slot on shutdown.

This reference remains single-writer and single-database. It rejects windows with multiple XIDs rather than trying to attribute concurrent source transactions. Do not run unrelated business writes into the published tables between slot initialization and receipt creation. The v1.3 exact publication inventory and DDL limitations remain unchanged.

It does not provide automatic primary/standby slot synchronization, failover-slot configuration, HA checkpoint replication, external effect coverage, schema migration support, continuous CDC, or a distributed transactional checkpoint database. A multi-host deployment needs an independently reviewed shared durable checkpoint/locking design and explicit failover policy.

## PostgreSQL semantics relied on

PostgreSQL documents that pg_logical_slot_peek_binary_changes returns binary changes without consuming them; pg_logical_slot_get_binary_changes consumes them. pg_replication_slot_advance moves the confirmed position, while logical slot progress can be replayed after server crash because slot state is persisted at checkpoints. The external signed checkpoint is therefore deliberately written first and used to deduplicate/reconcile a replayed slot.

References:
- https://www.postgresql.org/docs/18/functions-admin.html
- https://www.postgresql.org/docs/18/view-pg-replication-slots.html
- https://www.postgresql.org/docs/18/protocol-logical-replication.html

## CI

The existing PostgreSQL 16/17/18 matrix continues to run all v1.3 binary WAL tests. New live-database tests cover:
- persistent (non-temporary) slot creation and acknowledgement;
- checkpoint progression across two distinct committed source calls;
- exact receipt replay on a duplicate dispatch;
- simulated observer crash after checkpoint fsync but before slot acknowledgement, followed by successful repair/retry; and
- tampered checkpoint signature rejection.

These are maintainer-run integration tests against disposable PostgreSQL instances. They do not prove production availability or independent audit.
