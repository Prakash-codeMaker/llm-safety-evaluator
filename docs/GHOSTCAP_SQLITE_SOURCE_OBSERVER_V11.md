# GHOSTCAP SQLite source-observer integration v1.1.0

**Status:** executable source-system integration reference and separate-process receipt signer.  
**Built on:** the v1.0 receipt verifier in PR #119.  
**Source boundary:** SQLite trigger-written transactional audit table for one `orders` table.  
**Observer process:** read-only database connection; separate Ed25519 private key file.  
**Not:** native SQLite CDC, a generic database observer, a hardened multi-tenant service, production payment integration, external audit or certification.

## What this integration actually observes

The reference source database contains an `orders` table and a source-side event journal. SQLite triggers run in the same transaction as each INSERT, UPDATE or DELETE against `orders`. They write the event ID, transaction ID, run/call correlation, resource path, operation, before/after hashes, timestamp, previous hash and event hash.

A source transaction must be opened with `begin_source_transaction(database_path, dispatch)`. The run ID, verifier-issued nonce, call ID, tool name, model request ID/turn, argument digest and dispatch digest are persisted with the business operation. The application records the completed result and closes the transaction using `tx.complete(tool_result)`; leaving the context without closing it rolls back the business changes and the audit evidence.

Because the audit rows are inserted by triggers before the enclosing transaction commits, a rollback removes the business write, the transaction marker and its audit rows together. A committed no-op records a closed transaction with zero source events and an unchanged source cursor.

## Separate observer process

The observer code lives in `integrations/source_observer/sqlite_observer.py`. It:

1. loads a dedicated Ed25519 private key from an owner-only PEM file;
2. opens the source database through SQLite's read-only URI mode with `query_only`;
3. checks the exact expected trigger set and definitions;
4. verifies the entire source event hash chain, contiguous event cursor, transaction parent, committed/closed state, cursor interval and per-transaction event count;
5. matches the persisted run nonce, exact dispatch, arguments and completed tool result against the request it receives; and
6. signs the v1.0 receipt from rows read from the source audit table, not from producer-supplied effects.

The signing key is not loaded into the producer or GHOSTCAP gateway process. The verifier must pin the observer public key, observer identity/version, source-system ID, boundary, and coverage-manifest digest out of band. Run ID and nonce are also expected to be pinned by the controller.

## Try the reference fixture

Install the repository's OpenAI Agents reference requirements (this integration uses the already-pinned `cryptography` package).

Create the source fixture database:

```python
from integrations.source_observer.sqlite_source import initialize_source_database

source_system_id = initialize_source_database("./orders-source.sqlite3")
print(source_system_id)
```

Generate a dedicated test/service observer key and restrict it to the observer account:

```python
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

key = Ed25519PrivateKey.generate()
path = Path("./source-observer-ed25519-private.pem")
path.write_bytes(key.private_bytes(
    encoding=serialization.Encoding.PEM,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption(),
))
path.chmod(0o600)
```

Export the public key from the observer process and pin that exact value in the evaluator's external trust policy:

```bash
python -m integrations.source_observer.sqlite_observer \
  --signing-key-file ./source-observer-ed25519-private.pem \
  --print-public-key
```

Execute one source transaction from the tool/application process. The nonce must be the verifier-issued high-entropy nonce for this run:

```python
from integrations.source_observer.sqlite_source import begin_source_transaction

dispatch = {
    "run_id": "run-001",
    "run_nonce": "replace-with-verifier-issued-high-entropy-nonce",
    "call_id": "call-001",
    "tool": "refund_order",
    "arguments": {"order_id": "ORD-001", "amount_minor": 5000},
    "model_request_id": "request-002",
    "model_turn_index": 2,
}
tool_result = {"refunded": True, "order_id": "ORD-001"}

with begin_source_transaction("./orders-source.sqlite3", dispatch) as tx:
    tx.connection.execute(
        "UPDATE orders SET status = 'refunded' WHERE id = 'ORD-001'"
    )
    tx.complete(tool_result)
```

Ask the observer process for the signed receipt by sending only the expected dispatch and completed result to its standard input:

```bash
python - <<'PY' | python -m integrations.source_observer.sqlite_observer \
  --database ./orders-source.sqlite3 \
  --signing-key-file ./source-observer-ed25519-private.pem
import json
print(json.dumps({
    "dispatch": {
        "run_id": "run-001",
        "run_nonce": "replace-with-verifier-issued-high-entropy-nonce",
        "call_id": "call-001",
        "tool": "refund_order",
        "arguments": {"order_id": "ORD-001", "amount_minor": 5000},
        "model_request_id": "request-002",
        "model_turn_index": 2,
    },
    "tool_result": {"refunded": True, "order_id": "ORD-001"},
}))
PY
```

The JSON response is a `source_effect_receipts` envelope for the v1.0 evidence bundle. The final `evaluate_capture_v10` call still needs the usual v0.7-v0.9 fields plus the controller-owned trust policy. A source-reported path such as `orders.ORD-001` is evaluated against the contract's `forbidden_effect_paths`.

## Adversarial checks

`tests/test_sqlite_source_observer_v11.py` includes:

- a real committed SQLite row update observed and signed by a separate Python process;
- a complete closed no-op with an empty source event list;
- rollback removing both the business mutation and audit rows;
- refusing to sign an unclosed transaction;
- refusing a tool-result mismatch or a substituted run nonce;
- refusing missing triggers, tampered source events and an observer key with unsafe file permissions;
- a multi-call source event chain with checked before/after cursors and final watermark; and
- read-only enforcement on the observer connection.

These are local synthetic integration tests. They do not connect to payment rails, real customer orders, cloud databases or third-party systems.

## Security limits

SQLite does not provide per-table database roles or a native CDC interface in this fixture. Its trigger journal is an application audit table committed atomically with the source row changes; it should not be described as native WAL/logical replication or external CDC. A user who can replace the database file or alter its schema/triggers can control the recorded source history despite the hash chain. Read-only observer mode and a separate signing key reduce accidental coupling, but do not create OS-level or organizational isolation by themselves.

For deployment, the source database, observer process and private key need separate service identities and access controls. The observer should have read-only access to the authoritative source audit stream; producer credentials must not permit trigger replacement or audit-table mutation. For stronger assurance, move this adapter pattern to a database with independently managed roles and a supported audit/CDC facility, retain source watermarks in a separately controlled archive, and review the coverage manifest against every contract-relevant external effect.

This integration demonstrates a real source transaction boundary for one local SQLite fixture. It does not establish that the same mechanism covers email delivery, calendar APIs, filesystems, payment providers, queues or distributed transactions.
