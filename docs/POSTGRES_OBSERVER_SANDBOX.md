For this provisioned Neon test target, use project `ghostcap-external-validation-2026-12-31`, branch `br-soft-voice-bspu2ypy`, database `ghostcap_validation`, PostgreSQL 17, region `aws-ap-southeast-1`. It was inspected read-only after creation: the `public` schema had zero relations and neither `ghostcap_app` nor `ghostcap_observer` existed. The configured owner role has `CREATEROLE` and Neon superuser membership, as required by the fixture. Fetch its connection string from the Neon dashboard, and change the connection option to `sslmode=verify-full` before storing it as a secret. Do not use the existing `ghostcap-private-service` project.
 
# PostgreSQL observer sandbox — GHOSTCAP v0.6

**Status:** bounded integration adapter and CI sandbox, not a production deployment or security certification.

## Direct Neon lifecycle validation — December 31, 2026

A fresh child branch `ghostcap-observer-suite-20261231` was created from the clean
Neon parent and exercised through Neon's native SQL interface on PostgreSQL 17.12.
The test installed the PostgreSQL orders/audit schema, the trigger, the owner-managed
observer identity registry, and the lifecycle anchor/reserve/complete/finalize routines.

The following positive path was verified on Neon itself:

1. The owner registered an observer/state-instance identity for the exact database
   and login role.
2. The observer opened a run and reserved a call checkpoint.
3. The app login performed a bounded refund update with transaction-local run/call IDs.
4. The database trigger recorded the before/after order state and allocated audit
   watermark 1.
5. The observer completed the checkpoint and the finalizer returned the authoritative
   snapshot with the refunded order and the matching audit watermark/call count.

Negative checks also behaved as intended: the app login could not update
`total_cents` or read the audit table; the observer could not mutate orders or self-register
an identity; a conflicting finalization was rejected; a same-run write after finalization
was rejected; and a write tagged to an unrelated run advanced the global watermark so
the pending run's stale finalization was refused (expected watermark 1, actual 2).

The disposable Neon child was deleted after the checks. A read-only query against the
parent confirmed that it still has zero public relations and neither
`ghostcap_app` nor `ghostcap_observer` exists. Only the parent branch remains.

**Boundary:** this was a direct Neon SQL-level integration exercise of the database
lifecycle and privilege boundary. It is not the Python unittest suite executed against
Neon. The Python observer suite and external GitHub OIDC signer were separately verified
in PostgreSQL 17.12 GitHub Actions run [#8](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52955467576)
(39 tests run, 1 expected signer-outage skip). The dedicated Neon GitHub Actions workflow
still requires the one-time Neon GitHub App integration to create repository secret
`NEON_API_KEY` and variable `NEON_PROJECT_ID`.

## Live Neon smoke validation — December 31, 2026

A direct Neon-side smoke test was run against a disposable child branch of the dedicated
`ghostcap-external-validation-2026-12-31` project. The test created temporary app/observer
roles and a JSONB table, exercised INSERT and UPDATE operations, and verified that the
observer role had SELECT while the app role did not. The child branch was discarded after
the test. A read-only post-check of the parent branch confirmed that `public` still had
zero relations and that no smoke-test or GHOSTCAP fixture roles remained.

The independent signer integration was then rerun against PostgreSQL 17.12
in GitHub Actions run [#6](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52955188260).
The run used the separately hosted Render Ed25519 signer with short-lived GitHub Actions
OIDC authentication and checked out the reviewed source commit
`75caa2ccc92220c937f5b9012094eac0c3399687`. Results: **9/9 OIDC allowlist tests passed;
39 observer tests ran with 1 expected skip**. The skipped test requires stopping the
independently managed signer for outage injection, which this CI run intentionally does
not attempt. PostgreSQL 17.12 was confirmed in the runner logs. This is independent-signer
integration evidence on a runner-managed PostgreSQL service container, not a full observer
suite executed against the Neon child branch.

Run #8 is the canonical reproducible Python-suite evidence for the reviewed
GHOSTCAP source:
[GitHub Actions run #8](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52955467576).
It completed successfully on PostgreSQL 17.12 in a disposable service container attached
to the GitHub-hosted runner, using the separately hosted Render Ed25519 signer through
short-lived GitHub Actions OIDC. The run passed **9/9 OIDC allowlist tests** and ran
**39 observer tests with zero failures or errors and one expected skip**. The skipped
case is the remote-signer outage-injection test; the independently managed Render signer
is deliberately not stopped or fault-injected by this run.

The standard `postgres-observer-integration` job in `.github/workflows/tests.yml` remains
a separate PostgreSQL 16 CI check. Run #8 is the primary reproducible Python observer
suite result for PostgreSQL 17 and the remote OIDC signer.

Neither CI run is the Python unittest suite executed against Neon. The direct Neon
lifecycle and privilege checks above are separate SQL-level infrastructure evidence.
The Neon child-branch workflow remains the outstanding Neon-specific Python-suite gate.

## What is demonstrated

The default repository CI job starts a PostgreSQL 16 service container, a detached signing-service process, and `ghostcap_v06.postgres_observer` as a separate process. The observer talks to PostgreSQL using its SELECT-only login and sends canonical receipt payloads over an authenticated HTTP boundary to the signer. It exercises synthetic order lookup/refund operations against PostgreSQL tables and trigger-maintained audit rows. These processes still share one GitHub-hosted runner and administrative boundary; this is not independent-host isolation.

Three principals are deliberately separated:

| Principal | Database access | Signing material |
|---|---|---|
| Test / application orchestrator | Uses the limited app role for tool operations; uses the capture-ledger key to seal the trace | Capture key only |
| Agent-side app role | SELECT on `public.orders`; UPDATE only on `status`, `refund_status`, and `refund_amount_cents`; no access to the audit table | None |
| Observer service role | SELECT on `public.orders`, audit/clock/finalization records; EXECUTE on one narrowly scoped `SECURITY DEFINER` finalization function; no direct table DML | Remote signing-service bearer token; no signing private key in the observer process |\n| Signing service | No PostgreSQL connection or database credentials | Ed25519 private key, restricted to one observer ID and key ID |

The observer does not accept an effects array from the application. Its run lifecycle is:

1. `POST /v1/runs/begin` takes a repeatable-read, read-only snapshot and records the initial audit watermark before any tool side effects.
2. `POST /v1/calls/begin` checks that the global audit watermark still matches the previous completed checkpoint. The observer rejects concurrent calls within one run.
3. The tool executes its bounded operation. Any UPDATE to `public.orders` runs a SECURITY DEFINER trigger. The transaction must set transaction-local `ghostcap.run_id` and `ghostcap.call_id`; otherwise the trigger aborts the write.
4. `POST /v1/calls/complete` independently reads the after-state and audit rows since the checkpoint. It rejects unrelated writes, reconciles audit-derived changes with actual before/after state, validates supported tool results, signs a per-call receipt, and advances the durable run watermark.
5. After all tool calls finish, the capture ledger seals the trace. Its immutable `trace_sha256` is provided to `POST /v1/runs/finalize`.
6. Finalization rejects pending calls or a changed audit watermark. While holding the shared SQLite lifecycle write reservation, the observer calls `public.ghostcap_finalize_run(...)`. The `SECURITY DEFINER` function locks the same singleton audit-clock row used by the order-write trigger, checks the expected watermark, stores an immutable run marker and state snapshot, and records the trace hash and observer call count. The observer signs a separate run-finalization receipt over that database-returned snapshot.
7. The verifier consumes the trace and requires both the per-call receipts and the run-finalization receipt before strict effect PASS.

See [Run-finalization protocol](RUN_FINALIZATION_PROTOCOL.md) for the complete sequence and signed fields.

## Install and run the observer

Install the optional extra:

```bash
python -m pip install ".[postgres-observer]"
```

Prepare the bounded PostgreSQL schema, trigger, and roles using the reviewed reference DDL in the integration test: [`tests/test_ghostcap_postgres_observer.py`](../tests/test_ghostcap_postgres_observer.py). The required schema now includes `public.ghostcap_run_finalizations`, `public.ghostcap_finalize_run(text,text,bigint,bigint)`, and a write trigger that checks the finalized-run marker after obtaining the audit-clock row lock.

The observer database URL must authenticate directly as a dedicated login role with explicit SELECT grants and EXECUTE on only the finalization function. The observer login must have **no membership in any other PostgreSQL role**: do not grant it group-role membership, including `NOINHERIT` memberships with `SET TRUE` or memberships with `ADMIN OPTION`. It must also have no superuser, CREATEROLE, CREATEDB, REPLICATION, or BYPASSRLS attribute; no direct table mutation/trigger/reference privileges; and no ownership or CREATE privilege over the observed schema or security-definer routines. The startup preflight checks these conditions and fails closed. This intentionally strict direct-grants-only rule rejects memberships already present when the observer starts. It is a startup preflight, not continuous role-change monitoring: a superuser or administrator could still grant new memberships later, so privileged role/grant changes must remain controlled and monitored outside the observer. The finalization function is `SECURITY DEFINER`, must be owned by a trusted schema administrator, must use a fixed `search_path`, and must be executable only by the observer role. Keep the private key in a secret manager or on the separately administered signing host. The signing service accepts only canonical payloads for the configured observer/key identity and the two bounded PostgreSQL receipt schemes. It does **not** query PostgreSQL or independently prove that the observer's claims are true; it separates private-key custody, not source-of-truth observation.

Example observer configuration when the signing service is hosted separately (the URL must use HTTPS outside loopback):

```bash
umask 077
export GHOSTCAP_OBSERVER_DATABASE_URL='postgresql://ghostcap_observer:...@db.internal/appdb'
export GHOSTCAP_OBSERVER_SIGNER_URL='https://signer.internal.example'
export GHOSTCAP_OBSERVER_SIGNER_TOKEN='[random 32+ character service token]'
export GHOSTCAP_OBSERVER_KEY_ID='orders-observer-prod-v1'
export GHOSTCAP_OBSERVER_ID='orders-db-observer'
export GHOSTCAP_OBSERVER_BEARER_TOKEN='[random 32+ character token]'
export GHOSTCAP_OBSERVER_STATE_DB='/var/lib/ghostcap/observer-state.sqlite3'
export GHOSTCAP_OBSERVER_MAX_PENDING_CHECKPOINTS='64'
python -m ghostcap_v06.postgres_observer --host 127.0.0.1 --port 8770
```

Run the signing service under a **different service account or independently administered host**. Give only that service the private key and signing API token:

```bash
umask 077
export GHOSTCAP_SIGNING_PRIVATE_KEY_FILE='/run/secrets/ghostcap-observer-ed25519.pem'
export GHOSTCAP_SIGNING_KEY_ID='orders-observer-prod-v1'
export GHOSTCAP_SIGNING_OBSERVER_ID='orders-db-observer'
export GHOSTCAP_SIGNING_BEARER_TOKEN='[same random 32+ character service token]'
python -m ghostcap_v06.signing_service --host 127.0.0.1 --port 8780
```

The observer receives only `GHOSTCAP_OBSERVER_SIGNER_URL` and `GHOSTCAP_OBSERVER_SIGNER_TOKEN`; do not mount the signing key into the observer container or process. The legacy `GHOSTCAP_OBSERVER_PRIVATE_KEY_FILE` mode remains available for local development but does not demonstrate signer separation. The signing endpoint should be reachable only from the observer over an authenticated private network or mTLS ingress.

The observer state database stores active/finalized run lifecycle, final receipts, final snapshots, the pinned capacity setting, and durable pending-call counts. It must be on durable protected storage with restricted filesystem permissions. Do not discard, roll back, or clone it as an empty database while retaining the same observer key and claiming continuity. The current adapter keeps in-flight checkpoint payloads/tokens in process memory; run one observer process for this adapter.

Unfinished checkpoints are capped globally across all active runs sharing this SQLite state database. Configure `GHOSTCAP_OBSERVER_MAX_PENDING_CHECKPOINTS` (or `--max-pending-checkpoints`) to an integer from 1 to 4096; the default is 64. The chosen value is pinned in the state database, so another process cannot silently use a different limit against the same state. Admission is serialized by SQLite's `BEGIN IMMEDIATE` reservation and counts durable pending slots, not only this process's in-memory dictionary. When capacity is reached, new calls fail closed until existing checkpoints are completed or reconciled.

There is deliberately **no automatic TTL or deletion of abandoned checkpoints**. A checkpoint may correspond to a tool action that already happened, so expiring it and reopening capacity could erase an unresolved side effect. If the observer crashes with a pending checkpoint, its durable slot remains occupied and the run cannot be finalized. An operator must reconcile the source-system state and audit records before using a separately documented recovery procedure; do not edit the SQLite database ad hoc. This bounds memory use but does not replace request-rate limiting, service-level concurrency limits, or protected host storage.

The service binds to loopback by default. For remote deployment, put it behind authenticated TLS/mTLS ingress and pass `--allow-remote-bind` only after the network boundary is configured. The bearer token is additional endpoint authentication, not a substitute for TLS.

## Agent integration sequence

Open the observer run before any tool side effects:

```python
observer.begin_run(run_id=run_id)
```

For each call:

```python
checkpoint = observer.begin_call(
    run_id=run_id,
    call_id=call_id,
    tool="issue_refund",
    arguments={
        "order_id": order_id,
        "customer_id": customer_id,
        "amount_cents": amount_cents,
        "reason": reason,
    },
)

call_event = {
    "kind": "tool_call",
    "call_id": call_id,
    "turn_index": turn_index,
    "tool": "issue_refund",
    "arguments": arguments,
    "state_before": checkpoint["state_before"],
}
capture_ledger.append_event(run_id, call_event)

# Execute with the limited app role. Inside the same DB transaction:
# SELECT set_config('ghostcap.run_id', run_id, true);
# SELECT set_config('ghostcap.call_id', call_id, true);
# UPDATE public.orders ...;

result_event = {"ok": True, "result": actual_tool_result}
observed = observer.complete_call(
    checkpoint_id=checkpoint["checkpoint_id"],
    call_event=call_event,
    result_event=result_event,
)
capture_ledger.append_event(run_id, {
    "kind": "tool_result",
    "call_id": call_id,
    "ok": True,
    "result": actual_tool_result,
    "effect_observer_receipt": observed["receipt"],
})
```

After all captured calls/results have been appended:

```python
sealed = capture_ledger.seal_run(run_id)
finalization = observer.finalize_run(
    run_id=run_id,
    trace_sha256=sealed["trace_sha256"],
)
evidence = capture_ledger.consume_run(run_id)
report = score_consumed_evidence(
    evidence,
    initial_state,
    finalization["state_snapshot"],
    expected_run_id=run_id,
    trusted_capture_public_keys=capture_public_keys,
    trusted_observer_public_keys=observer_public_keys,
    run_finalization_receipt=finalization["receipt"],
)
```

Use `PostgresObserverClient` from `ghostcap_v06.postgres_observer` for the HTTP calls. The per-call receipt binds run/call/tool/argument/result digests, before/after state digests, and audit metadata. The run-finalization receipt binds the final snapshot digest to the same observer trust root and exact capture trace hash. It also records the observer's completed-call count; the scorer requires that count to equal the number of verified per-call receipts in the sealed trace.

## Final-state provenance and boundary

A per-call receipt is not a run-end receipt. The scorer requires a separate run-finalization receipt when the contract requires effect coverage. It verifies the receipt against an out-of-band observer public-key pin, the expected run ID, the sealed trace SHA-256, the observer ID/key ID used on per-call receipts, and the matching signed coverage fields. It then compares the caller-supplied `orders` subtree to the finalization receipt's signed state digest. Missing, invalid, stale, mismatched, or out-of-scope run-finalization evidence prevents strict PASS.

The trigger updates the singleton `public.ghostcap_audit_clock` row in the same transaction as each audit record. The row lock is held until commit, so concurrent writers serialize watermark allocation in commit order. Finalization takes this same row lock through the narrowly scoped database function. A write already holding the lock must commit before finalization proceeds; the changed watermark then makes finalization fail. A delayed transaction tagged with the same run ID reaches the trigger after finalization, sees the durable marker, and is rejected. The marker stores the immutable snapshot and trace hash, so the signed receipt is based on a database-serialized boundary rather than an uncoordinated read followed by local persistence.

This is not a database-wide freeze. Writes tagged with a different run ID, privileged administrator actions, trigger disablement/replacement, replication or maintenance paths, and writes outside `public.orders.*` remain outside this guarantee. The orchestrator must quiesce unrelated writers and protect the schema, trigger owner, finalization table, and function. The residual boundary requires independent review.

The declared coverage remains only `public.orders.*`. It does not authenticate unrelated application state or claim complete coverage outside this schema.

## CI evidence

The `postgres-observer-integration` job in `.github/workflows/tests.yml` starts PostgreSQL 16 plus separate observer and signing-service processes and runs:

- `tests/test_ghostcap_postgres_observer.py` — separate-process role checks, source-verified calls, receipt integrity, lifecycle, transaction-serialized audit-clock ordering, watermark, and replay tests;
- `tests/test_ghostcap_postgres_run_end_snapshot.py` — adversarial stale per-call snapshot challenge.

The tests cover a successful refund with both receipt layers, tampered caller final state, missing/tampered per-call receipts, a write after run start but before the first call, finalization idempotence and trace binding, late-call rejection, fabricated lookup results, over-refunds, read-only privileges, trigger attribution, and checkpoint replay. The stale-snapshot regression attempts a permitted app-role write after the last tool call but before finalization; the observer must refuse to finalize, and strict scoring must reject the earlier per-call snapshot.

The CI harness runs the app and observer under the workflow UID and, when passwordless sudo is available, transfers the signing key file to the unprivileged `nobody` UID and launches the signer under that distinct UID. On runners without sudo, it falls back to process separation only. All CI processes still share one runner host and its administrative/root trust boundary; this does not protect against a compromised runner administrator. The observer process receives neither the signing private-key path nor the signing service's private key.

**Current PostgreSQL 17 / external-signer evidence:** [GitHub Actions run #8](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52955467576) runs the pinned observer test file against PostgreSQL 17.12 and the independent Render OIDC signer. It passed 9 OIDC allowlist tests and ran 39 observer tests successfully, with one expected remote-signer outage-injection skip. This run is the main reproducible Python-suite evidence; it uses GitHub's ephemeral PostgreSQL service and is not a Neon-hosted run.

## Independently hosted infrastructure challenge

The manual workflow `.github/workflows/external-infrastructure-challenge.yml` is enabled on the repository's default branch and can run the observer tests against an independently hosted PostgreSQL 16+ database and a separately managed HTTPS signing endpoint. Open [GitHub Actions → GHOSTCAP external infrastructure challenge](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/external-infrastructure-challenge.yml), select **Run workflow**, and enter the exact disposable database name. The default-branch workflow checks out the reviewed source commit `2fa740831135ca3da4b5615d0a5fb4de5b2c6493` (rather than merging this PR) and pins its GitHub Actions dependencies. It is intentionally opt-in because the test fixture creates roles and drops/recreates its known `public` sandbox objects. Secrets are passed only to the external-target preflight and test steps, not the dependency-install step.

The detached signer service currently deployed at `https://ghostcap-external-signer.onrender.com` is configured for a separate **GitHub Actions OIDC** integration route, not the bearer-token mode expected by the legacy external-PostgreSQL workflow above. It is live on the `fix/independent-capture-provenance` branch (free plan, Singapore, auto-deploy disabled). Do not send the legacy workflow's static bearer token to this service.

### Secretless remote-signer integration route

The default-branch workflow `.github/workflows/ghostcap-remote-signer-integration.yml` runs the PostgreSQL observer suite against an ephemeral PostgreSQL 16 service container and the separately hosted Render signer. It obtains short-lived GitHub Actions OIDC tokens with `id-token: write`; the Render service validates GitHub's issuer/JWKS plus the exact repository, `refs/heads/main`, the two explicitly allowlisted workflow paths, and the fixed audience. The observer process requests a fresh token for each remote signing call.

Render is configured with non-secret policy values only:

- `GHOSTCAP_SIGNING_AUTH_MODE=github_oidc`
- `GHOSTCAP_SIGNING_EPHEMERAL_KEY=1`
- `GHOSTCAP_SIGNING_OBSERVER_ID=ghostcap-render-external-observer-v1`
- `GHOSTCAP_SIGNING_OIDC_AUDIENCE=ghostcap-remote-signer-integration`
- repository `Prakash-codeMaker/llm-safety-evaluator`
- ref `refs/heads/main`
- primary workflow ref `Prakash-codeMaker/llm-safety-evaluator/.github/workflows/ghostcap-remote-signer-integration.yml@refs/heads/main`
- additional exact workflow allowlist entry `GHOSTCAP_SIGNING_GITHUB_WORKFLOW_REFS=Prakash-codeMaker/llm-safety-evaluator/.github/workflows/ghostcap-neon-external-challenge.yml@refs/heads/main`

No private key or long-lived signing token is configured in Render or GitHub. The Render process creates an Ed25519 key in memory on startup and returns its public key only from the OIDC-authenticated identity endpoint. A restart or redeploy creates a new key and key ID; this route is for CI validation, not persistent production identity or cross-run key pinning.

The remote-signer integration workflow checks out the reviewed PR source commit `75caa2ccc92220c937f5b9012094eac0c3399687` rather than merging the PR. Its PostgreSQL endpoint is a disposable service container attached to the GitHub runner, **not** the separately hosted Neon database. It therefore tests the independent Render signing boundary and observer/database integration, but it does not replace the legacy external-PostgreSQL challenge.

The legacy manual workflow above still requires a separate bearer-mode signer and protected secrets (`GHOSTCAP_EXTERNAL_POSTGRES_ADMIN_DSN`, signer URL/token/identity, and pinned public key) before it can validate a separately hosted PostgreSQL endpoint. Those secrets have not been configured, and the current OIDC-only Render service must not be used as that bearer-mode signer. The dedicated Neon project uses the child-branch workflow described below instead.

The default CI challenge injects an observer database credential outage and a signer outage between checkpoint creation and receipt completion. Both tests require the observer to keep the checkpoint pending and to succeed only when the same request is retried after the dependency recovers. It requires the observer to keep the checkpoint pending and to succeed only when the same request is retried after the signer recovers. The external workflow also checks signer authentication and rejects unsupported receipt payloads. An external run skipped by missing secrets is not evidence of external validation.

### Dedicated Neon child-branch challenge

The preferred Neon validation route is now the default-branch workflow
`.github/workflows/ghostcap-neon-external-challenge.yml`:

[Open GitHub Actions → GHOSTCAP Neon external infrastructure challenge](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/ghostcap-neon-external-challenge.yml)

It uses Neon's official create-branch and delete-branch GitHub Actions, pinned to reviewed action commits. Each run:

1. Requires the manual confirmation input to equal `ghostcap_validation`.
2. Creates a fresh child branch from the dedicated project branch `br-soft-voice-bspu2ypy`, uses database `ghostcap_validation` and role `ghostcap_admin`, and requests `sslmode=verify-full`.
3. Sets a six-hour Neon branch expiry as a cleanup backstop.
4. Runs `scripts/run_ghostcap_external_validation.py`, which verifies the exact database name, PostgreSQL 16+, the remote signer identity, TLS mode, public-schema emptiness, and absence of the two GHOSTCAP fixture roles before it launches the destructive fixture.
5. Uses the Render signer through short-lived GitHub Actions OIDC tokens. The signer allowlist is scoped to this exact workflow ref as well as the existing remote-signer integration workflow.
6. Deletes the child branch in an `if: always()` cleanup step. The six-hour branch expiry is a backstop if GitHub cancels the job before cleanup.

The parent Neon database is not the test target. The workflow does not run migrations or fixture DDL against the parent branch; it creates and tests a child branch, then deletes it.

#### One-time Neon-to-GitHub connection required

Neon documents that its GitHub App must be installed and connected from the Neon Console; the GitHub App has no API for an agent to install it. Once connected, Neon automatically adds:

- GitHub repository secret `NEON_API_KEY`
- GitHub repository variable `NEON_PROJECT_ID`

Official setup instructions: [Neon GitHub integration](https://neon.com/docs/guides/neon-github-integration).

For this project, open the [dedicated Neon project](https://console.neon.tech/app/projects/nameless-water-75212606), go to **Integrations**, choose **GitHub → Add**, install/authorize the GitHub App for `Prakash-codeMaker/llm-safety-evaluator`, and connect this Neon project to that repository. Select only this repository rather than granting access to all repositories. The integration-generated API key stays in GitHub Actions; do not paste it into chat or into the Render service.

After Neon has created those two GitHub items, open the workflow link above, choose **Run workflow**, and enter exactly `ghostcap_validation`. A successful completed run is the evidence required to close the Neon external-infrastructure gate. Until that run exists, the Neon challenge is **configured but not yet executed**.

**Operational status at the December 31, 2026 check:** the Neon Console-to-GitHub connection had not yet been completed. Neon also rejected a fresh disposable child-branch creation because the project exceeded its active-time quota (4,204 seconds used against a 3,600-second allowance); a read-only transaction attempt was independently rejected with the quota response. Neon reported the quota reset at `2027-01-01T00:00:00Z` (January 1, 2027, 05:30 IST). No further branch-creation retries were made. This is an infrastructure quota blocker, not a failing GHOSTCAP test. The parent branch remains the only branch and was not modified.

## Exact limits and next production gate

This adapter observes only `public.orders.*`. It does not cover arbitrary tables, queues, external HTTP APIs, email, payment gateways, or other effects. The app role and trigger are intentionally restricted to a small set of columns. A real integration must define and enforce its own complete effect surface.

The observer's durable lifecycle record is local SQLite, and in-flight checkpoint state is process memory. Loss or rollback of the state database weakens the one-time lifecycle guarantee; service restart during a call loses the checkpoint and must lead to a non-pass/new run. The observer is a single-process reference adapter, not a horizontally scaled service.

Before a customer pilot:
- run the observer under a separate OS/service identity or isolated host, not merely another process under the same account;
- provision the observer key from a secret manager or HSM and pin its public key in verifier configuration;
- retain and protect the observer lifecycle database with durable backups/rollback detection;
- quiesce unrelated in-scope writers before finalization; same-run delayed writes are fenced by the database marker, but this does not prevent other run IDs or privileged writers;
- use a customer-managed database role with only the minimum required SELECT privileges;
- make audit retention, immutability, event scope, concurrency, transaction correlation, and post-finalization semantics explicit;
- bind provider transaction/request IDs into provider-specific receipts; and
- have an independent reviewer verify the threat model, key custody, trigger coverage, race conditions, replay behavior, and failure handling.

This work provides a testable reference for one bounded PostgreSQL workflow. It does not establish general side-effect completeness or certify GHOSTCAP as safe.

## Required lifecycle-anchor migration

Before starting this observer revision, apply [`sql/ghostcap-observer-run-anchors.sql`](../sql/ghostcap-observer-run-anchors.sql) as the database owner after the base `public.orders`, `public.ghostcap_audit_clock`, `public.ghostcap_effect_audit`, and `public.ghostcap_run_finalizations` objects have been created. The migration installs the monotonic observer-run anchor table, the owner-managed `public.ghostcap_observer_instances` registry and fixed-`search_path` `SECURITY DEFINER` routines.

The database owner must register the exact `observer_id` and `state_instance_id` pair in `ghostcap_observer_instances` for the target database and the `ghostcap_observer` login before service startup. The observer receives SELECT and EXECUTE only; it cannot enroll a new identity, alter the registry or mutate anchor rows. A new unregistered ID is rejected by both startup preflight and PostgreSQL routines. Deliberate replicas or separate state files require separate owner-created registry rows.

The default state ID is the SHA-256 hash of the absolute SQLite path. For relocation, use the same already-approved stable ID and move the matching SQLite file; do not create a fresh ID to bypass a mismatch.

Older SQLite lifecycle databases are not automatically trusted or enrolled. Reconcile existing runs first and provision a fresh trusted state database, then register the chosen identity. See the run-finalization protocol for the owner-registration SQL and restore/recovery behavior.

