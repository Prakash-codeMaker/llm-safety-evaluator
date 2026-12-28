# GHOSTCAP PostgreSQL WAL source observer v1.2.0

**Status:** executable integration reference with a separate observer process and database role.  
**Source boundary:** committed PostgreSQL row changes in one pinned database and one orders table.  
**Evidence source:** PostgreSQL logical decoding from the write-ahead log (WAL), not a trigger-written application audit table.  
**Output plugin:** PostgreSQL's built-in test_decoding example plugin.  
**Receipt format:** existing v1.0 Ed25519 source-effect receipt.  
**Not:** a production CDC connector, general-purpose database auditor, or evidence for effects outside this declared source boundary.

## Difference from SQLite v1.1

The SQLite adapter records effects in a trigger-written audit table. This PostgreSQL adapter instead opens a temporary logical replication slot before the tool call, then reads the committed transaction's row changes from PostgreSQL WAL. The slot is owned by the observer connection and is dropped when that connection closes.

The observer uses a dedicated non-superuser PostgreSQL role with the REPLICATION attribute. It can read source identity metadata but has no direct SELECT, INSERT, UPDATE or DELETE privileges on the business table. The source application uses a different non-superuser role. It can read and mutate the orders table and insert a single call-context marker, but it cannot create or alter tables, own the schema, or update/delete the context marker.

The context row binds a WAL transaction to a controller-supplied dispatch and tool result. It is **not** the source-effect evidence. Effects in the receipt are derived from decoded WAL row changes, not from that context row or a producer-supplied effects list.

## Output plugin limitation — important

This first implementation uses PostgreSQL's built-in test_decoding output plugin. PostgreSQL documents it as an example plugin, not as a production CDC format. It is useful here because its textual output exposes transaction boundaries and row images for an inspectable integration test. The fixture base64-encodes the row values before decoding, then checks both old and new row images for updates.

Do not deploy this text parser as a production CDC consumer. A production adapter should use the standard pgoutput logical replication protocol or a reviewed provider CDC interface, with versioned protocol decoding, durable slot/checkpoint ownership, failover handling, schema-change handling and operational monitoring.

Official documentation:
- https://www.postgresql.org/docs/18/logicaldecoding-example.html
- https://www.postgresql.org/docs/18/test-decoding.html
- https://www.postgresql.org/docs/18/functions-admin.html
- https://www.postgresql.org/docs/18/ddl-priv.html

## Provisioned source and roles

The source fixture provisions a disposable schema containing:

- orders(id_b64, row_b64), with REPLICA IDENTITY FULL so update/delete WAL records include old row images;
- ghostcap_call_context(call_id_b64, context_b64), insert-only for the application role; and
- ghostcap_source_meta, readable by the observer role for source identity/version verification.

The administrator creates two separate credentials:

| Role | Privileges |
|---|---|
| Application | SELECT/INSERT/UPDATE/DELETE on orders; INSERT only on ghostcap_call_context; no superuser, database/role creation, replication, or schema ownership |
| Observer | PostgreSQL REPLICATION; SELECT only on ghostcap_source_meta; no direct business-table privileges |

Provisioning requires wal_level=logical and at least one logical replication slot. The example creates a temporary logical slot for each observation. This avoids a permanent slot retaining WAL after an observer process crashes, but it is not a substitute for durable, monitored CDC checkpoints in production.

## Install and run

Install the optional driver separately from the GHOSTCAP core:

~~~bash
python -m pip install -e .
python -m pip install -r requirements-openai-agents-reference.txt
python -m pip install -r requirements-postgres-source-observer.txt
~~~

Start PostgreSQL with logical decoding enabled:

~~~bash
docker run --rm --name ghostcap-postgres \
  -e POSTGRES_PASSWORD=postgres \
  -e POSTGRES_DB=ghostcap_test \
  -p 5432:5432 \
  postgres:18 \
  -c wal_level=logical \
  -c max_replication_slots=10 \
  -c max_wal_senders=10
~~~

Provision a disposable source with an administrator DSN and separate passwords:

~~~python
import os
from integrations.source_observer.postgres_source import provision_postgres_source

source = provision_postgres_source(
    os.environ["GHOSTCAP_POSTGRES_ADMIN_DSN"],
    schema="ghostcap_orders",
    app_role="ghostcap_app",
    observer_role="ghostcap_observer",
    app_password=os.environ["GHOSTCAP_APP_PASSWORD"],
    observer_password=os.environ["GHOSTCAP_OBSERVER_PASSWORD"],
)
~~~

The tool/application process must use only source.app_dsn:

~~~python
from integrations.source_observer.postgres_source import begin_postgres_source_transaction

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

with begin_postgres_source_transaction(source.app_dsn, source.schema, dispatch) as tx:
    tx.upsert_order(
        "ORD-001",
        {
            "id": "ORD-001",
            "status": "refunded",
            "amount_minor": 5000,
            "currency": "USD",
        },
    )
    tx.complete(tool_result)
~~~

For a no-op, omit the order mutation but still call tx.complete(tool_result). This produces one committed correlated transaction with zero order-row effects. Leaving the context without complete rolls back the mutation and context together.

## Separate observer process protocol

The observer must open its temporary WAL slot **before** the source call. Its CLI uses a two-line JSON stream:

1. Send the exact dispatch JSON line. The observer creates the temporary slot and responds with a readiness record containing the starting LSN.
2. Execute and commit the source transaction using the application DSN.
3. Send the exact completed tool-result JSON line. The observer captures a WAL watermark, decodes changes, requires exactly one transaction with exactly one matching context INSERT, derives effects from the row changes, signs the receipt, and exits.

The observer DSN is supplied through the GHOSTCAP_SOURCE_OBSERVER_DSN environment variable. Run with:

~~~bash
python -m integrations.source_observer.postgres_observer \
  --schema ghostcap_orders \
  --signing-key-file ./postgres-source-observer-ed25519.pem \
  --stream-input
~~~

The Ed25519 private key must remain in the observer trust domain and be stored in an owner-only PEM file (0600 on POSIX). Pin the corresponding public key, source identity, observer version, source boundary and scope-manifest digest in the verifier's out-of-band trust policy. Never share the observer private key with the source application or GHOSTCAP evaluator.

## Fail-closed behavior and test plan

The PostgreSQL integration suite is designed to execute against actual PostgreSQL containers in a 16/17/18 CI matrix. It checks:

- a separate observer process signs a committed UPDATE decoded from WAL;
- a committed no-op produces a valid receipt with an empty business-effect list;
- a rolled-back mutation produces no committed source receipt;
- changed dispatch/nonce and tool-result bindings are rejected;
- an application write without a same-transaction context marker is rejected;
- a change to an unrecognized relation is rejected;
- multiple transactions in one observation window are rejected rather than ambiguously attributed;
- the observer role has no direct business-table privileges;
- the application role cannot create tables, update/delete context markers or obtain replication privileges; and
- unsafe observer-key file permissions are rejected.

The workflow audits the optional dependencies and runs the test suite against real PostgreSQL containers configured with wal_level=logical.

## Security and operational limits

This is a bounded reference, not a production source observer:

- test_decoding is an example plugin. Its text format is not a stable production wire contract.
- The observer deliberately supports one source transaction per observation window. Concurrent commits or multiple XIDs cause rejection. A production service needs a reviewed durable transaction-to-call correlation protocol and proper concurrency handling.
- Logical row decoding does not include DDL. This fixture relies on the app role not having schema ownership or DDL privileges; administrative schema changes remain a separate control-plane responsibility.
- The adapter covers one PostgreSQL database and one declared table. It does not establish that a tool has no other effects in email, payment APIs, queues, filesystems, remote databases or other external systems.
- The context row is an application-written binding marker, not an independently trusted audit record. Missing, multiple or mismatched markers fail closed, but controller identity and dispatch provenance remain separate trust requirements.
- Temporary slots avoid leaving a persistent slot behind after process exit, but production needs durable, monitored slots/checkpoints, restart/failover semantics, WAL-retention alarms, schema evolution and independently archived watermarks.
- Separate roles and signing keys are important controls, not proof of organizational independence, observer honesty, external review or certification.

All fixtures, records and signing keys are synthetic. No real customer database, payment provider, paid API or external business side effect is used. This PR does not alter the pinned v0.6 review target in PR #105 and does not close EVID-04.
