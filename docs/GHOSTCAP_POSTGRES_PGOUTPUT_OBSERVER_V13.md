# GHOSTCAP PostgreSQL pgoutput WAL source observer v1.3.0

**Status:** executable reference integration using PostgreSQL's built-in logical replication output plugin.  
**Source boundary:** one PostgreSQL database with a pinned database-wide publication inventory.  
**Evidence source:** binary pgoutput protocol messages decoded from PostgreSQL logical WAL.  
**Observer process:** separate non-superuser REPLICATION role, no business-table privileges, and a dedicated Ed25519 signing key.  
**Not:** a production CDC service, a general-purpose audit product, or proof that effects outside this database are absent.

## Improvements over v1.2

v1.2 used test_decoding and parsed its human-readable text. v1.3 uses PostgreSQL's standard pgoutput message format and a pinned, vendored protocol decoder. The observer reads binary output from pg_logical_slot_get_binary_changes, so it does not parse the example plugin's SQL-like text output and does not add an external runtime package.

The decoder is vendored from Dylan Merigaud's python-pgoutput-decoder repository at commit cba667544cdc804ef48b4d04460436e6515242b3. The upstream MIT license is preserved in integrations/source_observer/vendor/PGOUTPUT_MIT_LICENSE.txt. The vendored module has no imports beyond the Python standard library. Local code uses its typed message decoder; the SQL transport, role provisioning, row contract and receipt logic remain GHOSTCAP code.

The observer also requires a database-wide FOR ALL TABLES publication, verifies that INSERT/UPDATE/DELETE/TRUNCATE are enabled, checks the exact published table and column inventory before and after the observation window, and rejects any table inventory drift or unapproved relation DML. This is stricter than an explicit publication listing that could silently omit a newly added table.

## Why pgoutput

PostgreSQL documents pgoutput as the standard output plugin used by built-in logical replication. It emits structured transaction, relation and row messages. The decoder handles relation metadata, Begin/Commit boundaries, and Insert/Update/Delete messages, including full old row images when REPLICA IDENTITY FULL is set.

Official documentation:
- PostgreSQL 18 logical streaming replication protocol: https://www.postgresql.org/docs/18/protocol-logical-replication.html
- PostgreSQL 18 logical replication message formats: https://www.postgresql.org/docs/18/protocol-logicalrep-message-formats.html
- PostgreSQL 18 replication management functions: https://www.postgresql.org/docs/18/functions-admin.html
- PostgreSQL 18 CREATE PUBLICATION: https://www.postgresql.org/docs/18/sql-createpublication.html
- PostgreSQL 18 logical replication security: https://www.postgresql.org/docs/18/logical-replication-security.html

## Source and role provisioning

integrations/source_observer/postgres_source.py provisions a disposable schema with:

- orders(id_b64, row_b64), set to REPLICA IDENTITY FULL;
- ghostcap_call_context(call_id_b64, context_b64), which the app role may INSERT but cannot UPDATE or DELETE; and
- ghostcap_source_meta, readable by the observer role and containing the source identity, schema version, publication and application-role names.

It also creates a database-wide publication using FOR ALL TABLES and publishing INSERT, UPDATE, DELETE and TRUNCATE. PostgreSQL requires a superuser to create an all-tables publication. This fixture therefore needs an administrator/superuser DSN for initial provisioning. The source application and observer processes do not use that DSN.

| Role | Privileges |
|---|---|
| Application | SELECT/INSERT/UPDATE/DELETE on orders; INSERT only on ghostcap_call_context; no superuser, REPLICATION, database/role creation, schema ownership or schema CREATE |
| Observer | REPLICATION; SELECT on source metadata only; no direct business-table SELECT/INSERT/UPDATE/DELETE and no context UPDATE/DELETE |

The publication inventory is expected to contain exactly these three fixture tables and all of their columns, without row filters. An extra user table, missing table, changed column list, row filter, or altered publication operation set causes the observer to reject the receipt. This intentionally makes the fixture unsuitable for a database that already contains unrelated user tables; the administrator must provision it in a clean disposable database.

The database-wide publication is a coverage control, not a magical observation of every possible database or external side effect. It captures published persistent table DML within this PostgreSQL database. DDL itself is not emitted by pgoutput. The source application cannot perform DDL, and the observer checks publication inventory before and after each call, but administrative DDL still belongs to a separate control plane and trust domain.

## Install and run

Install only the existing optional PostgreSQL and crypto dependencies:

    python -m pip install -e .
    python -m pip install -r requirements-openai-agents-reference.txt
    python -m pip install -r requirements-postgres-source-observer.txt

No pgoutput PyPI package or other runtime dependency is installed; the minimal protocol decoder and its MIT notice are vendored in the repository.

Start PostgreSQL with logical decoding enabled:

    docker run --rm --name ghostcap-postgres \
      -e POSTGRES_PASSWORD=postgres \
      -e POSTGRES_DB=ghostcap_test \
      -p 5432:5432 \
      postgres:18 \
      -c wal_level=logical \
      -c max_replication_slots=10 \
      -c max_wal_senders=10

Provision a disposable source with an administrator DSN and distinct role passwords:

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

The application uses only source.app_dsn:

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

For a no-op call, do not mutate orders, but still call tx.complete(tool_result) so the context marker commits. Leaving the context without complete rolls back both the business mutation and context marker.

## Separate observer process protocol

The observer must open its temporary logical slot before the source call. Its command accepts the observer-only DSN through GHOSTCAP_SOURCE_OBSERVER_DSN:

    python -m integrations.source_observer.postgres_pgoutput_observer \
      --schema ghostcap_orders \
      --publication ghostcap_orders_pub \
      --signing-key-file ./postgres-source-observer-ed25519.pem \
      --stream-input

It uses a two-line JSON input protocol:

1. Send the exact controller dispatch. The observer validates the role and publication inventory, opens a temporary pgoutput logical slot, and emits a readiness record with the starting LSN.
2. Execute the tool's source transaction with source.app_dsn, then send the exact completed tool result.
3. The observer captures a WAL watermark, reads binary pgoutput messages only through that LSN, verifies one complete committed XID and one matching call-context INSERT, checks the publication inventory again, derives row effects from INSERT/UPDATE/DELETE messages, and signs the existing v1.0 receipt.

The private key is observer-only and must be stored in an owner-only PEM file (0600 on POSIX). Pin its public key, observer identity/version, source identity, boundary and postgres_scope_manifest_sha256 out of band in the verifier's trust policy.

## Fail-closed contract

The observer rejects:

- no committed XID, multiple XIDs, missing/duplicate Begin or Commit, or a commit outside the captured WAL window;
- no call-context INSERT, more than one context INSERT, a different call ID, or dispatch/result digest mismatch;
- DML in a relation outside the exact pinned schema/table set;
- TRUNCATE, logical messages, replication origins or unsupported protocol messages;
- UPDATE/DELETE without the full old row image;
- changed publication operations, a non-FOR ALL TABLES publication, a row filter, column list, extra/missing table, or publication inventory drift;
- observer/application role privilege drift, missing logical WAL, or unsafe signing-key file permissions.

A complete no-op may produce effects=[] only when the observer sees one committed, closed transaction with its matching call-context INSERT and no orders DML in the complete published inventory window.

## Live PostgreSQL integration tests

tests/test_postgres_pgoutput_observer_v13.py runs against real PostgreSQL instances in the CI matrix (16, 17 and 18). It covers:

- separate-process receipt over a real committed pgoutput UPDATE;
- INSERT and DELETE effects, including full old row images;
- complete no-op receipt;
- rollback and uncompleted source transaction;
- dispatch/nonce/result mismatch and an unannotated direct orders write;
- a new/out-of-scope table becoming part of the database-wide publication;
- more than one committed XID in the observation window;
- app/observer role restrictions and key-file permissions; and
- verifier strict-success conjunction with signed forbidden source effects.

The workflow audits optional dependencies and runs the same suite on each PostgreSQL version. All data and keys are synthetic. No customer data, payment provider, paid API or external business side effect is used.

## Limits that remain

This is a stronger, more structured source-observer reference, not a production CDC service or a guarantee that all real-world effects are captured:

- The decoder handles pgoutput protocol v1. Streamed large transactions, two-phase commits and parallel streaming are not enabled; the observer rejects multiple transaction IDs rather than guessing attribution.
- The fixture deliberately requires a clean database and a complete database-wide publication inventory. In managed environments where FOR ALL TABLES is unavailable, a separately administered explicit publication must be designed and reviewed; do not silently weaken the inventory checks.
- Logical row decoding does not include DDL. Schema-owner/admin changes require separately controlled change management and source-inventory validation.
- The adapter covers one PostgreSQL database and one declared business table. It does not observe payment processors, email, queues, filesystems, HTTP APIs, other databases or non-transactional effects.
- The app-written context row is a correlation marker, not an independent audit source. The observer reads actual effects from WAL, but controller dispatch provenance, observer identity, key custody and complete scope still require independent administration.
- Temporary slots are per-observation references. Production requires durable, monitored slot/checkpoint lifecycle, restart/failover behavior, WAL-retention alarms, schema evolution and externally archived watermarks.
- The vendored decoder is pinned to an unsigned upstream Git commit and distributed under its MIT notice. Review the upstream source and vendor diff as part of dependency governance.
- Separate processes, roles and keys are controls, not proof of organizational independence, observer honesty, external audit or certification.

This v1.3 PR does not alter the pinned EVID-04 review target in PR #105. It does not close EVID-04 and is not an independent audit or certification.
