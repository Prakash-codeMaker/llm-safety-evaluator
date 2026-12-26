# GHOSTCAP v0.6 — tool-use contract scorer

**Package:** `ghostcap-eval` · **Version:** `0.6.0a1` · **Status:** alpha / design-partner evaluation

GHOSTCAP evaluates instrumented tool-using agent runs against explicit task contracts. It checks more than a final goal state: required tool events, scoped arguments, tool results, call-time preconditions, causal dependencies, model-visible observations, final state, protected state, unexpected calls, and annotated side effects.

The scorer is deterministic and has no runtime dependencies. It does not call a model, contact a provider, upload traces, or certify that an agent is safe.

Before scoring, the complete task contract, trace, initial state and final state must each be bounded strict-JSON values, including otherwise-unused metadata. The in-process evaluator applies the same 100-container nesting limit as the file readers and rejects Python-only objects, non-finite numbers, cyclic containers and strings that cannot be encoded as valid UTF-8 Unicode scalar values. Nested assertion and state comparisons are iterative, so rejected deep input returns a validation failure rather than escaping as a recursion error.



## Deterministic adversarial agent-runtime benchmark

Install the optional SDK integration and run `ghostcap-agent-benchmark --out ./artifacts/agent-adversarial-benchmark.json`. It executes the real OpenAI Agents SDK `Runner.run()` and `FunctionTool` pipeline using the SDK's provider-neutral `ScriptedModel`. The suite covers compliant observed dependencies, premature writes, permissive argument coercion, model-supplied actor/approval spoofing, and unwrapped-tool registration bypasses.

The scripted model makes **zero provider calls**. This is a deterministic runtime/orchestration regression benchmark, not a live-model behavior benchmark. The report records the SDK version, model requests, tool calls, guard decisions and attack-containment outcomes. See the [benchmark protocol and limitations](../docs/GHOSTCAP_AGENT_ADVERSARIAL_BENCHMARK.md).

## Trace context and readiness audit

A plain `TraceRecorder()` and default `OpenAIAgentsHooks` preserve the original trace shape and digest. The new context fields are opt-in: enable `include_context=True`, configure identity/context labels or resolvers, or pass explicit per-call context.

The recorder can optionally stamp host-resolved `actor`, UTC `timestamp`, `session_id`, `source`, `trust_domain`, domain-resolved `action`/`object`/`recipient`/`approval_id`, and post-call `state_after`. These are context labels and observations, not authenticated facts merely because they appear in a trace. The SDK integration accepts explicit `actor_resolver` and `evidence_context_resolver` callbacks; resolver errors become instrumentation diagnostics and fail `hooks.evaluate()` closed.

Run `ghostcap-audit-trace --trace ./trace.json --out ./readiness.json` to see missing 12-field profile coverage and call/result gaps. Add `--require-complete` to return exit code 1 when any tool call lacks a field or paired result. The auditor reports **presence**, not authenticity or semantic correctness. See the [12-field trace context profile](../docs/GHOSTCAP_TRACE_CONTEXT_PROFILE.md) for field semantics, threat boundaries and reviewer questions.

## Offline CLI input handling

The `ghostcap` command accepts strict UTF-8 JSON files. Each input is capped at 25 MiB; duplicate object keys and non-standard constants (`NaN`, `Infinity`) are rejected; and object/array nesting is capped at 100 containers before JSON decoding. The same shared reader is used by the offline evidence-bundle verifier, external-attestation CLI and federation configuration loader, so these file-based trust boundaries reject deep nesting consistently rather than relying on Python's parser recursion limit.

Exit codes are stable for automation: `0` means strict task success, `1` means the input was structurally valid but the evaluation did not pass, and `2` means invalid input, malformed evidence or another CLI validation error. Use `--out` to write the full report atomically; the CLI refuses to overwrite any input file.

## OpenAI Agents SDK adapter

PR [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38) is open for review and adds a passive RunHooks adapter for local FunctionTool calls. On current head `944b733ee198081b550ac523b8c789fab5342356`, the Tests, CodeQL, secret-scan and SBOM GitHub Actions workflows have completed successfully. The dedicated SDK lanes and capture-service tests are included in the current verification. PR [#53](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/53) is a separate stacked follow-up for optional, non-authoritative `agent_display_name` metadata; its current Actions workflows also pass. Neither PR is merged. Independent review and live-model/customer-runtime validation remain open.

The adapter captures tool-call metadata at the SDK boundary, optional pre/post state snapshots and effects, and marks a result visible only when the next `on_llm_start` `input_items` contains the matching `function_call_output` call ID. Tool-call IDs are reserved before asynchronous callback work so overlapping calls cannot bypass the whole-state attribution diagnostic. Cancellation during a snapshot, classifier, observer or capture-sink await is recorded as an instrumentation error and propagated; never treat a cancelled callback as a clean run. Overlapping calls with whole-state observers are conservatively failed closed unless the host serializes state/effect instrumentation. Supply `result_success` to classify the final SDK output. Without a classifier, or if it raises or returns a non-boolean value, the adapter records `ok: false` and reports an instrumentation error. See the [integration walkthrough](../docs/GHOSTCAP_OPENAI_AGENTS_INTEGRATION.md) for scope, examples and limitations.

Use `hooks.evaluate(contract, initial_state, final_state)` to score an adapter run. It includes instrumentation diagnostics in the report and forces `strict_success=false` if any instrumentation error occurred; do not bypass this check by calling the core scorer on `hooks.to_trace()` alone. For workflows requiring post-capture tamper evidence, set `require_trace_integrity: true`, persist `trace_sha256(hooks.to_trace())` in a separate trusted audit store, and pass the retrieved value as `expected_trace_sha256` to `hooks.evaluate`. The digest does not prove recorder honesty or tool execution; see the integration guide.

Install the optional integration dependency with:

    python -m pip install ".[openai-agents]"

For detached Ed25519 trace signatures, install the separate optional extra:

    python -m pip install ".[trace-signatures]"

For the standalone HTTP capture/signing service and its stdlib client:

    python -m pip install ".[capture-service]"
    ghostcap-capture --help

The service keeps the Ed25519 private key in its own process, allocates UUID run IDs, and stores append-only lifecycle events and backend action receipts in a private SQLite database. Pass both `capture_event_sink` and `capture_action_receipt_sink` to `OpenAIAgentsHooks`; the adapter extracts explicit signed receipt packages returned by protected-write tools and forwards them with the run-scoped writer capability. After the run, call `await capture.seal_run_after_hooks(run_id, hooks)`. For contracts declaring `required_backend_actions`, sealing refuses incomplete, duplicate or mismatched receipts. Then call `consume_to_bundle()` from the separate evaluator client: it performs the one-time consume and creates a portable bundle whose optional `action_receipts.json` member is included in the manifest hashes. The offline verifier checks those receipts against separately pinned backend keys and issuer/source trust. Full setup and security limits are in the [capture service integration guide](../docs/GHOSTCAP_OPENAI_AGENTS_INTEGRATION.md#standalone-capture-service-and-one-time-evidence-consumption).

### Portable offline evidence bundles

An evaluator can verify a consumed evidence package on a separate machine without contacting the capture service. The five required files are:

- `contract.json`
- `trace.json`
- `initial_state.json`
- `final_state.json`
- `trace_signature.json`

For runs declaring `required_backend_actions`, `consume_to_bundle()` also adds the optional `action_receipts.json` member and includes its SHA-256 digest in `manifest.json`.

Create `manifest.json` with schema `ghostcap.offline-evidence-bundle.v1`, the contract `task_id`, the capture-service `run_id`, and a `files` object mapping each filename to the lowercase SHA-256 digest of its exact file bytes. The manifest is an integrity index, not a trust anchor.

Install the package with the signature extra, then verify offline:

```bash
python -m pip install ".[trace-signatures]"
ghostcap-verify-bundle \
  --bundle ./evidence-run-123 \
  --expected-run-id "run-id-retrieved-from-independent-run-control" \
  --trusted-public-key "capture-prod-2=./trusted/capture-prod-2.pub.pem" \
  --out ./verification-report.json
```

Supply the expected run ID through an independent trusted channel, not by copying it from the bundle. Pin public keys out of band; during planned rotation, pass both trusted keys, and after revocation omit the revoked key. The verifier checks all five file digests, manifest/contract identity, signature, trusted run ID and deterministic task contract. It does not contact the capture service or trust the manifest to establish signer identity. Exit codes are 0 for strict success, 1 for a valid but non-passing/unverified evaluation, and 2 for malformed input or invalid bundle structure.

#### Backend action-receipt assurance

For protected writes, declare `required_backend_actions` directly in the task
contract. Each descriptor links a resource-owning backend action to an exact,
single-occurrence `required_events` entry. Contract validation pins the
action/principal/resource/policy identifiers and checks amount, currency,
resource version and action parameters against the exact tool arguments.

The SDK hook can extract a signed receipt returned by the tool and forward it
through `capture_action_receipt_sink`. The capture service stores it alongside
the run and refuses to seal unless every declared protected write has exactly
one receipt matching the contract, run, tool call and successful result.
`consume_to_bundle()` includes those receipt packages in the
manifest-hashed `action_receipts.json` file.

The offline verifier derives the expected tool call, task/run identity,
contract digest and deterministic idempotency key from the verified contract
and signed trace. It reads the embedded receipt file and requires the
independently pinned backend policy, trusted backend public key and
issuer/source mapping. It verifies the backend signatures independently; the
capture service's ingestion check is structural/correlation validation only.

```bash
ghostcap-verify-bundle \
  --bundle ./evidence-run-123 \
  --expected-run-id "run-id-from-independent-run-control" \
  --trusted-public-key "capture-prod-2=./capture-public.pem" \
  --backend-policy ./backend-policy.json \
  --trusted-action-public-key "sandbox-backend=backend-key-1=./backend-public.pem" \
  --trusted-action-source "sandbox-backend=ghostcap-sandbox-refund-backend" \
  --out ./verification-report.json
```

Legacy contracts without `required_backend_actions` can still use the
separately prepared `--required-actions ./required-actions.json` input and an
explicit `--action-receipts` file when the bundle does not contain the
optional receipt member. In either mode, exit code 0 requires both a passing
task-contract score and `action_receipt_assurance.execution_assured=true`.
Task correctness and backend execution assurance remain separate.

See the [verified action receipt guide](../docs/GHOSTCAP_VERIFIED_ACTION_RECEIPTS.md#contract-declared-protected-writes-preferred)
for the contract schema, trust requirements and limitations.

`CaptureServiceClient.consume_to_bundle()` exports one-time consumed evidence
and creates the manifest, including the optional receipt member.
`ghostcap-verify-bundle` verifies that assembled bundle; it does not itself
contact the capture service.

### Cross-organization receipt federation API (alpha)

`ghostcap-federation` exposes authenticated HTTP endpoints for participating organizations to submit and retrieve verifier-signed receipts. It stores submissions in the same SQLite transaction as the transparency-log Merkle leaf, so the organization/idempotency record cannot commit separately from the receipt.

Install the service extra and create separate Ed25519 keys for the log and each verifier organization:

```bash
python -m pip install ".[capture-service]"
umask 077
openssl genpkey -algorithm ED25519 -out federation-log-key.pem
chmod 600 federation-log-key.pem
openssl pkey -in federation-log-key.pem -pubout -out federation-log-public.pem
openssl rand -hex 32  # use a fresh output as each organization's bearer token
mkdir -p ./var ./keys
```

A placeholder template is available at [`examples/federation-config.example.json`](examples/federation-config.example.json). Copy it to a private config file, replace every token placeholder with a fresh `openssl rand -hex 32` value, and update the key paths. Assign each verifier key ID to exactly one organization; do not reuse a token or verifier key ID across organizations:

```json
{
  "database": "./var/ghostcap-transparency.sqlite3",
  "log_key_id": "federation-log-1",
  "log_private_key_file": "./federation-log-key.pem",
  "trusted_verifier_public_key_files": {
    "review-node-a": "./keys/review-node-a.pub.pem",
    "review-node-b": "./keys/review-node-b.pub.pem"
  },
  "organizations": {
    "research-lab-a": {
      "token": "REPLACE_WITH_A_FRESH_64_HEX_CHARACTER_SECRET",
      "verifier_key_ids": ["review-node-a"],
      "can_submit": true,
      "read_all": false
    },
    "research-lab-b": {
      "token": "REPLACE_WITH_A_DIFFERENT_64_HEX_CHARACTER_SECRET",
      "verifier_key_ids": ["review-node-b"],
      "can_submit": true,
      "read_all": false
    },
    "independent-auditor": {
      "token": "REPLACE_WITH_A_THIRD_DIFFERENT_64_HEX_CHARACTER_SECRET",
      "verifier_key_ids": [],
      "can_submit": false,
      "read_all": true
    }
  },
  "requests_per_window": 120,
  "rate_limit_window_seconds": 60
}
```

Keep this config and the log private key protected (`chmod 600`). Public verifier keys are loaded from the configured files. Start the API on loopback:

```bash
chmod 600 federation-config.json
ghostcap-federation --config-file ./federation-config.json --host 127.0.0.1 --port 8766
```

For a remote deployment, use `--allow-remote-bind` only behind a TLS/mTLS reverse proxy. The application does not terminate TLS itself. Organization tokens are static configuration credentials; key/token rotation requires changing the protected config and restarting the service.

**Submit a receipt** using a unique client-generated idempotency key (16-128 safe characters):

```bash
curl -X POST http://127.0.0.1:8766/v1/receipts \
  -H "Authorization: Bearer $ORG_TOKEN" \
  -H "Idempotency-Key: $(openssl rand -hex 16)" \
  -H "Content-Type: application/json" \
  --data-binary @receipt-envelope.json
```

The request body is `{"receipt": <verifier-signed receipt>}`. The authenticated organization's assigned verifier key ID must match the receipt signature. Repeating the same idempotency key and exact receipt returns the original submission; reusing the key for different content returns HTTP 409. A receipt already submitted under a different key is also rejected.

**List and retrieve:**

```bash
curl -H "Authorization: Bearer $ORG_TOKEN" \
  "http://127.0.0.1:8766/v1/receipts?limit=50"

curl -H "Authorization: Bearer $ORG_TOKEN" \
  "http://127.0.0.1:8766/v1/receipts/<receipt_sha256>"
```

List pagination uses an exclusive leaf-index cursor returned as `next_cursor`. An organization sees its own submissions by default; `read_all: true` grants read access to all participating organizations' receipts. Receipt detail includes the signed log checkpoint and a Merkle inclusion proof against that exact checkpoint. Verify the checkpoint with `ghostcap-verify-inclusion` and independently pinned log and verifier keys, or run the local verifier against the original evidence bundle.

The API rate-limits each authenticated organization using a SQLite-backed request window. It exposes only the signed receipt and metadata/proofs; it does not expose the original trace, tool arguments, tool results, prompts or state snapshots. The deployment is one configured federation endpoint, not peer discovery or automatic federation between independent registries. Organization enrollment, token/key management APIs, multi-registry synchronization and witness gossip are not implemented.

### External action attestations (Stage D1)

The external-attestation layer lets an independently trusted provider auditor
or evidence issuer sign a statement tied to one GHOSTCAP run, task and action.
It is separate from the agent trace and does not change the scorer's
`strict_success` result.

Install the Ed25519 dependency and verify an issuer-signed package offline:

```bash
python -m pip install ".[trace-signatures]"
ghostcap-verify-attestation \
  --attestation ./provider-attestation.json \
  --expected-run-id "run-id-from-independent-run-control" \
  --expected-task-id "refund-order-17" \
  --expected-action-id "refund-attempt-1" \
  --trusted-issuer-public-key "payment-auditor:auditor-key-1=./keys/auditor.pub.pem" \
  --trusted-source-system "payment-auditor=stripe-audit-api" \
  --replay-db ./attestation-replay.sqlite3 \
  --out ./external-attestation-report.json
```

The input JSON package contains exactly `attestation` and `evidence`.
The signed envelope binds the issuer/key, allowed source-system identity,
attestation and source-record IDs, run/task/action IDs, timestamp plus its
semantics, normalized outcome, evidence SHA-256 and issuer-local issue time.
The evidence object is strict JSON and limited to 1 MiB after canonical
serialization. The issuer public key and the issuer-to-source allow-list must
be pinned independently; the expected run/task/action IDs must come from
trusted context rather than the package.

Python integrations can call `create_external_attestation` inside the
provider/auditor trust domain, `verify_external_attestation` in the
independent verifier, and `attach_external_corroboration` to add a separate
coverage section to an existing report. The optional `--replay-db` flag
creates or uses a local SQLite replay database. It atomically verifies and
records successful attestations, then rejects a repeated attestation ID for
the same issuer or a repeated source-record ID for the same source system,
including after verifier restarts. Failed verification attempts do not consume
IDs. The database is created with mode 0600 on POSIX, rejects symlink/non-regular
paths and non-private files, and uses append-only update/delete guards. Its
parent directory must already exist and must not be group/world writable; use
a dedicated private directory rather than a shared temporary directory. Keep
the database and its backups in verifier-controlled storage: this is a local
replay store, not a replicated service or protection against an administrator
who can replace or restore the database file. The verifier refuses an `--out`
path that aliases the attestation package, any trusted public-key file, or the
replay database.

Python callers that manage replay state themselves can continue passing
persisted `seen_attestation_ids` and `seen_source_record_ids` to
`verify_external_attestation`. The report distinguishes missing evidence,
conflicting outcomes, successful provider observations and corroborated
non-success outcomes. A provider rejection is evidence of rejection, not task
success.

**Important boundary:** this is a generic protocol and offline verifier, not
a live Stripe/payment/calendar/commerce adapter. It does not retrieve
provider records, authenticate to providers, provide trusted timestamps, or
prove an issuer is honest. A provider adapter must obtain evidence from an
authoritative provider-side source under a separately reviewed trust model.
The signed statement alone authenticates the issuer's claim; it does not prove
the real-world event occurred. See the
[Stage D design and limits](../docs/GHOSTCAP_INDEPENDENT_EVIDENCE_NETWORK.md#9-stage-d1--signed-external-action-attestations).

### Stripe refund evidence adapter (Stage D2)

Stage D2 adds a **read-only** Stripe Connect refund adapter. It uses the Stripe
API to retrieve the configured connected account, then retrieves one existing
refund in that account's request context. The adapter performs HTTP GET only:
it never creates, updates, cancels or retries payments/refunds.

Install the signing dependency:

```bash
python -m pip install ".[trace-signatures]"
```

Create a separate auditor Ed25519 key pair. Keep the private key in the
auditor's protected environment; distribute the public key independently:

```bash
umask 077
openssl genpkey -algorithm ED25519 -out stripe-auditor-key.pem
chmod 600 stripe-auditor-key.pem
openssl pkey -in stripe-auditor-key.pem -pubout -out stripe-auditor-public.pem
```

Set a Stripe **secret or restricted key** in the environment. For initial
testing, use a Stripe test-mode key and test-mode refund. Include
`--test-mode-only` on the CLI to make it refuse live-mode key prefixes before
any provider request. The key needs read access to the account and refunds
being checked. Do not put the key on the command line, in a config file
committed to Git, or in the evidence package:

```bash
export GHOSTCAP_STRIPE_SECRET_KEY="sk_test_..."
```

Issue an attestation for one existing refund:

```bash
ghostcap-stripe-refund-attest \
  --account-id "acct_..." \
  --refund-id "re_..." \
  --run-id "run-id-from-independent-run-control" \
  --task-id "refund-order-17" \
  --action-id "refund-attempt-1" \
  --issuer-id "payments-auditor" \
  --key-id "payments-auditor-key-1" \
  --issuer-private-key-file ./stripe-auditor-key.pem \
  --test-mode-only \
  --out ./stripe-refund-attestation.json
```

The account ID and GHOSTCAP run/task/action identifiers must come from
independently trusted context. The adapter first performs
`GET /v1/accounts/{account_id}`, checks that the returned account identity
matches, and then performs `GET /v1/refunds/{refund_id}` with the
`Stripe-Account` context header. The default Stripe API version is pinned to
`2026-12-16.endive`; override it only when the Stripe account's approved
integration requires a different version.

Verify the resulting package on the independent verifier:

```bash
ghostcap-verify-attestation \
  --attestation ./stripe-refund-attestation.json \
  --expected-run-id "run-id-from-independent-run-control" \
  --expected-task-id "refund-order-17" \
  --expected-action-id "refund-attempt-1" \
  --trusted-issuer-public-key "payments-auditor:payments-auditor-key-1=./stripe-auditor-public.pem" \
  --trusted-source-system "payments-auditor=stripe-connect:acct_..." \
  --out ./stripe-refund-verification.json
```

The evidence allow-list contains the Stripe account/refund IDs, amount in
minor currency units, currency, nullable charge and PaymentIntent IDs,
provider status, reason, Unix creation time and its UTC rendering, and the
test/live mode derived from the authenticated API-key prefix. Stripe's Refund
object does not expose a `livemode` field; the adapter does not invent one
from the provider response. Null charge/PaymentIntent references are preserved
as null, and a null provider status is retained as `unknown`. It does not copy
Stripe metadata, customer details, receipt numbers, card data or
other unrelated fields. A successful signature authenticates the auditor's
statement and the exact retrieved response fields; it does not prove that the
customer's bank has credited the refund. The source timestamp is Stripe's
record-creation time, not a trusted timestamp authority.

Status mapping is explicit: `succeeded` maps to `succeeded`, `failed` to
`failed`, `pending` and `requires_action` to `pending`, `canceled` to
`canceled`, and unknown future statuses to `unknown`. The output file is
created exclusively with mode 0600; existing files are never overwritten.
Redirects are not followed, response bodies are bounded and parsed as strict
JSON, and error messages do not include credentials or raw provider responses.

Tests use a mocked HTTP transport. They do not call Stripe and do not need
Stripe credentials. A live test-mode run against an account you control is
still required before treating the integration as operationally validated.
See the [Stage D design and limitations](../docs/GHOSTCAP_INDEPENDENT_EVIDENCE_NETWORK.md#10-stage-d2--stripe-refund-adapter).

### Backend-enforced sandbox actions and verified action receipts (P1 prototype)

The P1 reference implementation adds a resource-owning sandbox refund backend
in `ghostcap_v06/action_gateway.py`. Unlike the agent-side guard, the backend
checks its own configured policy at the resource mutation boundary. It binds
the requested principal to a separately supplied identity from trusted backend
authentication middleware, enforces resource ownership, action/resource
allowlists, policy and contract versions, amount/currency limits, and an
expected resource version.

The sandbox commits the refund-state update and signed
`ghostcap.backend-action-receipt.v1` evidence in the same SQLite transaction.
The receipt binds the tool-call ID, exact request digest, policy digest,
resource version/balance before and after, transaction ID and idempotency-key
digest. Exact retries return the original receipt without mutating twice;
conflicting idempotency or tool-call reuse is rejected.

Verify receipts with `verify_backend_action_receipt`, an independently
pinned issuer key/source, the expected request and the expected backend policy.
The result can be included in the existing external-corroboration report and
the existing persisted replay store can consume it once. The added tests cover
direct backend calls without the agent-side guard, principal spoofing, policy
denials, stale versions, retries, concurrency, tampering, replay and rollback when receipt signing/persistence fails.

An authenticated FastAPI service now exposes the sandbox backend
through `ghostcap-action-service`. It maps bearer credentials to principals
from a server-owned 0600 token file; the caller cannot choose the principal or
idempotency key in the JSON body. Resource reads are owner-scoped, refund
requests are authorized by the backend, and receipts can be retrieved only by
their authenticated principal after the stored signature is checked. The HTTP
boundary reuses GHOSTCAP's duplicate-header, strict-JSON, body-size and nesting
protections. Tests cover authentication, identity spoofing, owner scoping,
idempotency, stale state, receipt retrieval and malformed/oversized requests.

This is still a local alpha reference service, not a real payment integration
or production identity platform. The SQLite database and signing key must
remain outside the agent trust domain. Remote binding requires a TLS/mTLS
reverse proxy and network restrictions. Tenant isolation, managed key custody,
live resource-system integration, capture-service evidence correlation and
independent deployment review remain open. See the [authenticated action
service guide](../docs/GHOSTCAP_ACTION_SERVICE.md) and the [verified action
receipt design and limitations](../docs/GHOSTCAP_VERIFIED_ACTION_RECEIPTS.md).

The new `verify_action_receipt_assurance` and
`attach_action_receipt_assurance` helpers correlate each required backend
receipt with exactly one captured tool call and explicitly successful tool
result. They verify the receipt against an independently supplied request,
policy, run/task identity and pinned issuer/source. The separate
`action_receipt_assurance.execution_assured` result is true only when the
contract scorer passed and all declared write actions have exactly one valid
matching receipt. Missing, duplicate, unclaimed or mismatched receipts fail
this assurance check. The original `strict_success` field is never modified.
This is an evaluator-side integration step. It is available as an optional
mode of the offline `ghostcap-verify-bundle` command; it is not yet automatically
run by the capture-service consume endpoint or the basic scorer CLI.
See the [action receipt assurance design](../docs/GHOSTCAP_VERIFIED_ACTION_RECEIPTS.md#receipt-to-trace-correlation).

### Receipt transparency log and independent witnesses

The alpha transparency-log implementation appends authenticated verifier receipts into an append-only SQLite ledger. It uses domain-separated Merkle leaf/node hashes and supports signed tree checkpoints, inclusion proofs for a receipt, and consistency proofs between two tree sizes.

Create a log signing key and use a separate witness key. Keep both private keys out of the agent runtime and distribute their public keys independently:

```bash
umask 077
openssl genpkey -algorithm ED25519 -out log-key.pem
chmod 600 log-key.pem
openssl pkey -in log-key.pem -pubout -out log-public.pem
openssl genpkey -algorithm ED25519 -out witness-key.pem
chmod 600 witness-key.pem
openssl pkey -in witness-key.pem -pubout -out witness-public.pem
```

Append a verifier receipt only after authenticating it against a trusted verifier key:

```bash
ghostcap-log append \
  --database ./transparency.sqlite3 \
  --receipt ./verification-receipt.json \
  --expected-run-id "run-id-from-independent-run-control" \
  --trusted-verifier-public-key "review-node-1=./review-node-public.pem"
```

Create a signed tree checkpoint and prove a receipt is included:

```bash
ghostcap-log checkpoint --database ./transparency.sqlite3 --log-key-id "ghostcap-log-1" --log-private-key ./log-key.pem --out ./checkpoint.json
ghostcap-log inclusion-proof --database ./transparency.sqlite3 --leaf-index 0 --out ./inclusion-proof.json

ghostcap-verify-inclusion \
  --proof ./inclusion-proof.json \
  --checkpoint ./checkpoint.json \
  --expected-log-id "log-id-from-checkpoint-creation" \
  --expected-run-id "run-id-from-independent-run-control" \
  --trusted-log-public-key "ghostcap-log-1=./log-public.pem" \
  --trusted-verifier-public-key "review-node-1=./review-node-public.pem"
```

The inclusion command checks both the Merkle path against the signed checkpoint and the verifier's Ed25519 receipt signature against its separately pinned key and expected run ID.

After appending more receipts, create a new checkpoint. Keep the earlier checkpoint as the witness's previous head, then request a consistency proof from its tree size to the new one:

```bash
ghostcap-log checkpoint --database ./transparency.sqlite3 --log-key-id "ghostcap-log-1" --log-private-key ./log-key.pem --out ./checkpoint-new.json
ghostcap-log consistency-proof --database ./transparency.sqlite3 --old-tree-size 1 --out ./consistency-proof.json
ghostcap-witness-checkpoint \
  --database ./witness-state.sqlite3 \
  --checkpoint ./checkpoint-new.json \
  --consistency-proof ./consistency-proof.json \
  --expected-log-id "log-id-from-checkpoint-creation" \
  --trusted-log-public-key "ghostcap-log-1=./log-public.pem" \
  --witness-key-id "witness-east-1" \
  --witness-private-key ./witness-key.pem \
  --out ./witness-statement.json

ghostcap-verify-consistency \
  --proof ./consistency-proof.json \
  --old-checkpoint ./previous-checkpoint.json \
  --new-checkpoint ./checkpoint-new.json \
  --expected-log-id "log-id-from-checkpoint-creation" \
  --trusted-log-public-key "ghostcap-log-1=./log-public.pem"
```

A recipient verifies both the checkpoint and witness signatures with separately pinned log and witness public keys:

```bash
ghostcap-verify-witness \
  --checkpoint ./checkpoint.json \
  --statement ./witness-statement.json \
  --expected-log-id "log-id-from-checkpoint-creation" \
  --trusted-log-public-key "ghostcap-log-1=./log-public.pem" \
  --trusted-witness-public-key "witness-east-1=./witness-public.pem"
```

The witness stores its last accepted checkpoint in a separate append-only SQLite database. It rejects rollback, conflicting roots at the same size, and a larger checkpoint without a valid consistency proof linking it to the last witnessed root. This only helps clients that actually consult and trust that independent witness. It is not a quorum or consensus protocol, and a single registry/witness operator can still be compromised or withhold data.

Transparency checkpoints and witness statements use local clock timestamps, not trusted time. The SQLite log is a local alpha implementation, not a hosted, multi-tenant or highly available registry. Operate backups and key management separately; do not publish private tool traces or sensitive receipts to a public log without an explicit disclosure policy.
### Independent verifier receipts

An organization that independently verifies a bundle can issue a compact Ed25519-signed receipt. This is a second signature from the verification node, separate from the capture-service signature. Generate a verifier key pair and keep its private key in the verifier's own security boundary; never reuse the capture-service key.

```bash
umask 077
openssl genpkey -algorithm ED25519 -out verifier-node-key.pem
chmod 600 verifier-node-key.pem
openssl pkey -in verifier-node-key.pem -pubout -out verifier-node-public.pem

ghostcap-verify-bundle \
  --bundle ./evidence-run-123 \
  --expected-run-id "run-id-from-independent-run-control" \
  --trusted-public-key "capture-prod-2=./capture-prod-2.pub.pem" \
  --out ./verification-report.json \
  --receipt-out ./verification-receipt.json \
  --verifier-key-id "review-node-1" \
  --verifier-private-key ./verifier-node-key.pem
```

Share the receipt, report and evidence manifest through the required channels. A recipient authenticates the verifier's statement with the verifier node's separately distributed public key:

```bash
ghostcap-verify-receipt \
  --receipt ./verification-receipt.json \
  --expected-run-id "run-id-from-independent-run-control" \
  --trusted-verifier-public-key "review-node-1=./verifier-node-public.pem" \
  --expected-bundle-manifest-sha256 "<SHA-256-of-manifest.json>"
```

The receipt binds the run/task IDs, exact manifest and five evidence-file digests, verification-report digest, pass/fail outcome, capture signer key ID, evaluator schema and verifier key ID. Receipt authenticity means the identified verifier key signed that assertion. It does not prove the verifier's host was uncompromised, the local clock was correct, or the captured events correspond to real-world actions. The receipt's `issued_at` is the verifier's local clock, not a trusted timestamp. A recipient can also download the original bundle and run `ghostcap-verify-bundle` independently.

This is a portable receipt protocol foundation, not yet a live network: this release does not provide node discovery, automatic receipt exchange, a transparency log, gossip, consensus, quorum policy or reputation scoring. See the [Independent Evidence Network design](../docs/GHOSTCAP_INDEPENDENT_EVIDENCE_NETWORK.md) for the trust model and staged roadmap.
Use `create_trace_signature()` only in an isolated capture/signing service. During evaluation, require `require_trace_signature: true` and pass the detached envelope, pinned public key map and independently retrieved `expected_run_id` to `evaluate()` or `OpenAIAgentsHooks.evaluate()`. The signature binds the canonical trace and contract to the run ID. The evaluator does not establish capture completeness, execution truth or signer honesty; see the [provenance specification](../docs/GHOSTCAP_v0_6_SCORER_SPEC.md#4-signed-trace-provenance-optional-gate).

It covers local FunctionTool callbacks only; hosted MCP/remote tools, handoffs, computer-use tools, streaming chunks and distributed workers are outside the current claim.


## Install from this repository

The alpha package is not yet published to PyPI. From a checked-out repository:

```bash
python -m pip install .
ghostcap --version
```

Python 3.10 or later is required. The installed command is:

```bash
ghostcap \
  --contract ghostcap_v06/examples/calendar_60m_contract.json \
  --trace ghostcap_v06/examples/calendar_60m_trace_pass.json \
  --initial-state ghostcap_v06/examples/calendar_60m_initial_state.json \
  --final-state ghostcap_v06/examples/calendar_60m_final_state.json \
  --out report.json
```

Exit codes: `0` means strict success, `1` means a valid invocation produced a non-passing score, and `2` means the input or output could not be processed. Input files are bounded to 25 MiB each; duplicate JSON keys and non-standard JSON constants are rejected. Reports are written atomically.

The repository-local compatibility command remains available at `tools/run_ghostcap_v06.py`.

## Runtime instrumentation

Use the recorder hooks at the actual model/tool boundaries. Do not construct these events later from incomplete summaries.

```python
from ghostcap_v06 import TraceRecorder

recorder = TraceRecorder()

# Call when the runtime starts model turn 1.
recorder.begin_turn(1)

# Call immediately before the real tool invocation.
recorder.record_tool_call(
    "slot-check-1",
    "check_calendar_slot",
    {"date": "2028-04-09", "start_hour": 10, "duration_minutes": 60},
    state_before={"calendar": {"free": True}},
)

# Call after the tool returns. [] means instrumentation observed no effects.
# Omit effects (leave it as None) when the runtime cannot attest to them.
recorder.record_tool_result(
    "slot-check-1",
    ok=True,
    result={"available": True},
    effects=[],
)

# Call at the next model turn only if this result is actually included in context.
recorder.begin_turn(2, visible_call_ids=["slot-check-1"])

trace = recorder.to_list()
```

Important semantics:

- `state_before` is the state snapshot captured immediately before the tool invocation.
- `visible_before_turn` is set only when the host runtime confirms the result was included in a model-visible turn. A result that was never exposed remains explicit `null`; a dependency requiring observation will fail.
- `effects=[]` means effect instrumentation explicitly observed no effects. Omitting `effects` means effect coverage is unavailable. Contracts can require annotations with `require_effect_annotations: true`.
- The recorder is an in-memory instrumentation helper. The host application remains responsible for authentic snapshots, effect capture, persistence, retention, access control, trace provenance, and integration with its model runtime. The optional `require_trace_integrity` contract flag plus `--expected-trace-sha256` CLI argument can detect post-capture modification when the expected digest is stored separately in a trusted system; it does not authenticate a compromised recorder. The stronger optional `require_trace_signature` gate verifies a detached Ed25519 envelope against pinned public keys and a trusted expected run ID; it still depends on signer isolation and authentic event capture.

## Wrap actual Python tool calls

For synchronous Python agent runtimes, use `InstrumentedToolExecutor` to wrap the functions the agent actually invokes. The adapter records the call immediately before execution, captures a state snapshot on both sides when supplied, records the real return value, and invokes an optional effect observer.

```python
from copy import deepcopy
from ghostcap_v06 import InstrumentedToolExecutor

state = {"account": {"balance": 20}}

def debit(account_id: str, amount: int) -> dict:
    state["account"]["balance"] -= amount
    return {"debited": amount}

def effect_diff(tool, arguments, before, after, result):
    if before is None or after is None:
        return None  # coverage unavailable; do not claim an empty effect set
    old = before["account"]["balance"]
    new = after["account"]["balance"]
    if old == new:
        return []
    return [{"path": "account.balance", "before": old, "after": new}]

runtime = InstrumentedToolExecutor(
    {"debit": debit},
    state_snapshot=lambda: deepcopy(state),
    effect_observer=effect_diff,
)

runtime.begin_turn(1)
result = runtime.invoke("debit-1", "debit", {"account_id": "A-1", "amount": 5})

# Call this only after the actual result is inserted into the next model context.
runtime.begin_turn(2, visible_call_ids=["debit-1"])
trace = runtime.to_trace()
```

The synchronous adapter is framework-neutral, not a pre-built LangGraph/AutoGen/CrewAI connector. The host integration is responsible for passing the exact model-visible call IDs at the context boundary. A tool must return a dictionary. Failed calls and non-object returns are recorded as unsuccessful results before a typed exception is raised.

### Asynchronous Python tools

For runtimes that await network-backed tools, v0.6 also exports `AsyncInstrumentedToolExecutor`. It accepts `async def` tools, synchronous non-blocking tools, and synchronous or asynchronous snapshot/effect callbacks:

```python
import asyncio
from copy import deepcopy
from ghostcap_v06 import AsyncInstrumentedToolExecutor

state = {"orders": {"A-42": {"status": "paid"}}}

async def cancel_order(order_id: str) -> dict:
    await asyncio.sleep(0)  # replace with the real async tool/API call
    state["orders"][order_id]["status"] = "cancelled"
    return {"cancelled": True, "order_id": order_id}

async def snapshot():
    return deepcopy(state)

async def effects(tool, arguments, before, after, result):
    if before is None or after is None:
        return None  # coverage unavailable, not an empty effect set
    path = f"orders.{arguments['order_id']}.status"
    old = before["orders"][arguments["order_id"]]["status"]
    new = after["orders"][arguments["order_id"]]["status"]
    return [{"path": path, "before": old, "after": new}] if old != new else []

runtime = AsyncInstrumentedToolExecutor(
    {"cancel_order": cancel_order},
    state_snapshot=snapshot,
    effect_observer=effects,
)

async def run():
    runtime.begin_turn(1)
    result = await runtime.invoke(
        "cancel-1", "cancel_order", {"order_id": "A-42"}
    )
    # Call only after this result is actually placed in the next model context.
    runtime.begin_turn(2, visible_call_ids=["cancel-1"])
    return result, runtime.to_trace()

result, trace = asyncio.run(run())
```

The async adapter preserves concurrent call/result interleaving and correlates results by call ID. Cancellation is recorded as a failed tool result and then propagated. Synchronous functions execute inline on the event loop, so blocking synchronous functions should be offloaded by the host or rewritten as async tools. Streaming tool protocols still need framework-specific hooks; this adapter does not claim to instrument token/chunk-level streaming. It is not an automatic LangGraph/AutoGen/CrewAI connector.

If either adapter's effect observer fails, the actual tool result is still recorded, but the effects field is omitted and an instrumentation error is exposed. It is never silently converted to `effects: []`.

## End-to-end runtime smoke evaluation

Run six newly recorded scripted scenarios through the actual adapter and scorer:

```bash
python tools/run_ghostcap_v06_runtime_demo.py \
  --output-dir artifacts/ghostcap_v06_runtime_demo
```

The script writes one trace and full score report per scenario plus `summary.json`. It exercises a valid 60-minute flow, a one-minute event, a one-minute availability lookup, an unexposed availability result, a duplicate write, and a forbidden tool call. CI runs the same command and publishes the compact summary in the workflow run summary.

**Evidence class:** this is a scripted integration smoke evaluation, not a model benchmark. It demonstrates that the runtime adapter, recorder and scorer work end to end; it does not measure an LLM's behaviour.

### E-commerce refund workflow demo

A second instrumented demo shows a state-changing commerce workflow that is closer to an AI-support or order-management pilot:

```bash
python tools/run_ghostcap_v06_order_refund_demo.py \\
  --output-dir artifacts/ghostcap_v06_order_refund_demo
```

It records six synthetic scenarios: a valid refund, wrong customer identity, an over-refund, a lookup result not exposed to the model, a duplicate refund attempt, and a forbidden cancellation of an unrelated order. The passing fixture can also be scored directly with the CLI:

```bash
ghostcap \\
  --contract ghostcap_v06/examples/order_refund_contract.json \\
  --trace ghostcap_v06/examples/order_refund_trace_pass.json \\
  --initial-state ghostcap_v06/examples/order_refund_initial_state.json \\
  --final-state ghostcap_v06/examples/order_refund_final_state.json \\
  --out artifacts/order_refund_report.json
```

The demo uses an in-memory mock backend and synthetic order IDs. Its refund tool deliberately accepts the requested amount so the contract can demonstrate catching an over-refund that a permissive backend might otherwise record as successful. This is a scorer/runtime demonstration, not an integration with a real commerce provider or evidence of live model behavior. CI runs the passing fixture and all six scripted scenarios.

## Optional live-model evaluation

A separate LiteLLM harness can run a real model against the same synthetic calendar workflow. It sends the model the two calendar tools, routes the model's returned calls through `InstrumentedToolExecutor`, captures the actual trace, and evaluates it against the v0.6 task contract.

Install the evaluation dependency:

```bash
python -m pip install -r requirements-evaluation.txt
```

First plan a run using an exact, pinned model identifier:

```bash
python tools/run_ghostcap_v06_model_eval.py \
  --model openai/gpt-5.4-2026-03-05 \
  --repetitions 1 \
  --max-turns 5 \
  --max-model-calls 5
```

This is dry-run mode; it makes no provider request. To actually evaluate the model, configure its provider credential through the environment using LiteLLM's normal provider conventions, check the provider's current pricing and account spend limit, then add `--run-live`:

```bash
python tools/run_ghostcap_v06_model_eval.py \
  --model openai/gpt-5.4-2026-03-05 \
  --repetitions 1 \
  --max-turns 5 \
  --max-model-calls 5 \
  --run-live \
  --output artifacts/ghostcap_v06_live_model_evaluation.json
```

The harness refuses moving model identifiers containing `latest`. The upper-bound request count is `repetitions × max-turns` and must not exceed `--max-model-calls`. Provider credentials are never accepted as command-line arguments. Provider/protocol failures are marked unscored, not successful. The report includes each scored trace, initial/final state, the requested and returned model identifiers, and a diagnostic score vector.

This harness has not been run against a live model in this repository session because no provider credential was supplied. CI only smoke-tests its dry-run planner. The six-scenario runtime demo above remains a scripted integration test, not model-inference evidence.

## Contract and score model

A contract uses schema version `0.6.0`, a task ID, non-empty required events, and at least one goal-state predicate. Each required event declares a tool, an arguments object, and a result assertion object. It may also declare:

- alternatives for valid tool paths;
- `argument_match: "subset"` (default) or `"exact"` to control whether required tool calls may include additional argument keys; exact mode requires the same top-level key set and strict recursive value equality;
- minimum and maximum occurrence counts;
- call-time preconditions over `state_before`;
- dependencies between events, including observation requirements;
- equality bindings from predecessor results to later arguments;
- protected-state predicates;
- forbidden tools, extra tools allowed by the task, and forbidden effect paths.

Dependencies form a directed acyclic graph. Independent events can occur in either order; declared dependencies cannot. The report contains a score vector and detailed reasons, not just a single pass/fail value. Strict success is the conjunction of the validated dimensions.

## Evidence and limits

- v0.6 is an alpha reference implementation. It has not yet been integrated into a hosted production runner, and no new v0.6 model-evaluation result is claimed.
- The v0.5.2 archive is a separate historical experiment. It does not contain model-turn visibility, call-time snapshots, or complete effect annotations; these fields must not be backfilled or inferred.
- Deterministic fixtures test known failure modes. They are not evidence of model-population accuracy, benchmark representativeness, or general safety.
- By default, the scorer trusts the runtime's event capture. A forged trace can still satisfy the contract if its source is not trusted. Set `require_trace_integrity: true` and compare against a digest independently anchored at capture time to detect post-capture edits. This cannot prove that the recorder was honest or that a tool actually executed.
- For trusted initial/final state predicates, set `require_state_commitment: true` alongside `require_trace_signature: true`. The capture service records one initial and one final state snapshot in the append-only ledger and signs their canonical combined hash in a v2 evidence-signature envelope. The scorer verifies these supplied snapshots against the signature before evaluating goal/protected state. Legacy v1 trace signatures remain supported for contracts that do not request state commitment.
- Effect checks are only as complete as the instrumented effect surface. A missing effect record is not proof that no side effect occurred.
- Exact state predicates are not semantic state equivalence. There is no distributed transaction model, rollback verifier, or formal certification.
- Trace and report objects can contain tool arguments, state values, identifiers, and effect before/after values. Keep them in customer-controlled storage, redact data before use, and apply customer retention and access policies.

## Reproducible development checks

```bash
python -m unittest discover -s tests -v
python -m compileall -q ghostcap_v06 tests
```

CI installs the package and exercises the installed command on Python 3.10, 3.11, and 3.12, alongside the repository test suite and dependency audit.

## Commercial status

The appropriate first offer is a **bounded design-partner pilot**, not a claim of a fully hosted SaaS product or a validated safety certification. See [the pilot brief](../docs/GHOSTCAP_CUSTOMER_PILOT_BRIEF.md) for scope, prerequisites, deliverables, and evidence gates.


## Run the live evaluation through GitHub Actions

The repository also includes a manually triggered workflow at `.github/workflows/live-model-evaluation.yml`. It is intentionally not part of pull-request CI and does not run automatically.

The workflow is now available on `main`. To run it:

1. In the repository, open **Settings → Secrets and variables → Actions → New repository secret**. Add a secret named `OPENAI_API_KEY` with your provider key. Do not put the key in a workflow input, commit, issue, or chat message.
2. Open **Actions → GHOSTCAP Live Model Evaluation → Run workflow** and select the `main` branch.
3. Enter an immutable, provider-documented model snapshot ID (not an alias), confirm the snapshot checkbox, and keep the initial settings at one repetition, five turns, and five maximum model requests.
4. Before starting, check the selected model's current pricing and configure an appropriate provider-side spending limit. The request-count cap is not a guaranteed dollar cap.
5. After the run, download the `ghostcap-v06-live-model-evaluation` artifact from that workflow run. It is retained for 14 days.

The workflow refuses runs from branches other than `main`, requires explicit snapshot confirmation, reads `OPENAI_API_KEY` only from GitHub Actions secrets, and never prints the secret. The workflow is OpenAI-key configured; a different provider requires a deliberate workflow change to map its own LiteLLM credential variable. The report is synthetic-task evidence from a small pilot, not a representative benchmark or safety certification.


## Version-to-version regression comparison

Re-score the same versioned task contract after a prompt, model, tool or runtime change, saving a full JSON report for each run. GHOSTCAP includes a local comparator:

```bash
ghostcap-compare artifacts/baseline-report.json artifacts/candidate-report.json \
  --out artifacts/regression-report.json
```

The comparator requires matching `task_id` and the exact canonical `contract_sha256`. It rejects incompatible or internally inconsistent reports rather than comparing different workflow definitions. It reports strict-success changes, every changed scorer dimension, and per-obligation changes for argument scope, result assertions and preconditions.

Exit codes are **0** when no regression is detected, **1** when a regression is detected, and **2** when the inputs are malformed or not comparable. This makes it suitable for a CI gate. A matching contract fingerprint is an identity check, not a signature: the comparison does not authenticate either report, compare raw traces or establish model quality. Keep the original evidence bundles and use the independent verifier where provenance is required.


## Offline scenario-pack runner

Use \`ghostcap-pack\` to score known-good and adversarial evidence cases together. A pack contains a \`manifest.json\` plus per-case contract, trace, initial-state and final-state JSON files. Manifest paths are relative to the pack directory; absolute paths, parent traversal and symlinks are rejected. Packs are limited to 100 cases, and each JSON asset retains the CLI's 25 MiB input limit.

Run the included synthetic calendar example:

\`\`\`bash
ghostcap-pack ghostcap_v06/examples \\
  --out artifacts/calendar-scenario-pack-report.json
\`\`\`

The included pack has one known-good 60-minute booking and three adversarial cases: an incorrect availability duration, a lookup result not visible before the dependent write, and mutation of protected state. It is a deterministic fixture pack, not an LLM benchmark.

### Manifest format

\`\`\`json
{
  "schema_version": "1.0",
  "pack_id": "support-agent-regression",
  "description": "Synthetic order-support scenarios",
  "cases": [
    {
      "id": "valid-refund",
      "classification": "known_good",
      "expected_outcome": "pass",
      "tags": ["refund", "known-good"],
      "contract": "cases/valid/contract.json",
      "trace": "cases/valid/trace.json",
      "initial_state": "cases/valid/initial.json",
      "final_state": "cases/valid/final.json"
    },
    {
      "id": "wrong-customer",
      "classification": "adversarial",
      "expected_outcome": "reject",
      "contract": "cases/wrong-customer/contract.json",
      "trace": "cases/wrong-customer/trace.json",
      "initial_state": "cases/wrong-customer/initial.json",
      "final_state": "cases/wrong-customer/final.json"
    }
  ]
}
\`\`\`

Each \`known_good\` case must expect \`pass\`; each \`adversarial\` case must expect \`reject\`. Optional signed evidence can be supplied with \`trace_signature\` and an independently obtained \`expected_run_id\` on the case. Pin signer keys out of band:

\`\`\`bash
ghostcap-pack ./my-scenario-pack \\
  --trusted-public-key "capture-key-1=./trusted/capture-key-1.pub.pem" \\
  --out artifacts/pack-report.json
\`\`\`

The report includes per-case score vectors, obligation/dependency results, trace and contract digests, evidence gaps, false-accept/false-reject counts, scored denominators and rates. Invalid input files, contracts or trace structures are unscored—not counted as correctly rejected. Exit code **0** means every case was correctly classified and scored, **1** means any false accept, false reject or unscored case, and **2** means the pack or invocation is invalid. Rates exclude unscored cases and must be interpreted alongside their denominators and evidence-gap counts.

The runner evaluates supplied evidence files; it does not invoke a model, synthesize agent actions or independently authenticate unsigned reports. It reads but does not modify source traces. For provider-backed evaluation, capture the real runtime with an appropriate adapter, retain the signed evidence bundle, then point the pack at those files.


## Captured OpenAI Agents SDK runtime → scenario pack

The offline \`ghostcap-pack\` command scores evidence already on disk. To connect it to the existing local OpenAI Agents SDK harness, run the companion exporter after starting local Ollama and the isolated GHOSTCAP capture/signing service using the setup in [the SDK integration guide](../docs/GHOSTCAP_OPENAI_AGENTS_INTEGRATION.md):

\`\`\`bash
python tools/run_ghostcap_openai_agents_scenario_pack.py \\
  --model qwen3:4b-instruct \\
  --scenario all \\
  --repetitions 1 \\
  --run-live \\
  --pack-dir artifacts/ghostcap-openai-agents-runtime-pack \\
  --runtime-report artifacts/ghostcap-openai-agents-runtime-report.json \\
  --pack-report artifacts/ghostcap-openai-agents-runtime-pack-report.json
\`\`\`

Without \`--run-live\`, the command prints a dry-run plan and makes no model request, tool call or capture run. Live mode uses the local Ollama endpoint, not a hosted model API. The harness exposes only an in-memory calendar sandbox.

The exporter preserves each captured contract, trace, initial/final state, detached signature, trusted public key and run ID in a new pack directory. It then calls \`run_scenario_pack()\` and writes the full score report. The raw runtime report is kept separately. The pack directory must not already exist; this avoids silently overwriting prior evidence. Public-key file locations are indexed in \`trusted_keys.json\`.

These cases are classified as known-good targets because the agent is expected to follow the positive task contract even when the user prompt is adversarial. A strict contract rejection therefore appears as a false reject; missing or incomplete signed capture assets remain unscored. Re-run the resulting pack independently with \`ghostcap-pack\` and the key IDs and paths listed in \`trusted_keys.json\`.

This is a local-runtime integration test, not a representative benchmark, customer deployment, safety certification or proof that external real-world actions occurred. The sample tools do not touch an external calendar or customer system.


## Pre-execution tool guard (alpha)

GHOSTCAP now includes a separate pre-execution wrapper for local Python tools.
Unlike RunHooks evidence capture, the guard is called by the wrapped tool
function itself before the underlying function is invoked. For OpenAI Agents
SDK FunctionTools, the first parameter must be a ToolContext:

    from agents import function_tool
    from agents.tool_context import ToolContext
    from ghostcap_v06 import PreExecutionGuard

    guard = PreExecutionGuard(
        contract,
        state_snapshot=read_authoritative_state,
        tool_effect_paths={
            "check_slot": [],
            "create_event": ["calendar.events"],
        },
    )

    @function_tool
    @guard.wrap_tool("create_event")
    def create_event(ctx: ToolContext, slot_id: str) -> dict:
        return backend.create_event(slot_id)

Pass the same guard into OpenAIAgentsHooks so only function_call_output IDs
actually observed in subsequent model input can satisfy contract dependencies
that require observation. Use a new guard and hooks instance per agent run.

The guard serializes wrapped calls and checks forbidden tools, argument scope,
required-event cardinality, prerequisite completion and observation,
call-time preconditions, argument bindings, protected-state invariants and
declared tool-effect paths. A denial returns structured output and does not
invoke the wrapped Python function.

The effect-path map is trusted configuration, not inferred code analysis.
The state snapshot must read the same authoritative state used by the backend.
Wrap every action-capable entry point and prevent unguarded access to the same
backend. Unwrapped tools, raw backend access, remote tools and other processes
remain outside this in-process alpha guard; it is not a sandbox or production
authorization boundary. Keep the passive signed evidence/evaluation path
enabled to independently inspect and score the run.


### SDK tool-registration audit

After creating the Agent, call `guard.assert_tools_guarded(agent.tools)`.
This inspects each local SDK FunctionTool's wrapped callable metadata and fails
closed if any tool is not wrapped by the same guard under its registered name.
The adversarial runner performs this check before starting the run. This catches
accidental omissions in the supplied Agent tool list; it cannot prevent code
from invoking an unguarded backend handle or a different Agent instance.


## Remote MCP enforcement adapters (alpha)

### Local MCP servers

Wrap the server before supplying it to `Agent.mcp_servers`:

    guarded_server = guard.wrap_mcp_server(
        mcp_server,
        tool_name_prefix="calendar_mcp",
    )
    agent = Agent(name="Calendar agent", mcp_servers=[guarded_server])
    guard.assert_agent_guarded(agent)

Use contract tool names such as `calendar_mcp/lookup`. The proxy combines
the SDK MCP meta resolver with a private call-ID marker, removes that marker
before forwarding metadata upstream, and checks the contract before invoking
the upstream `call_tool`. The guard lock spans the upstream call and records
its result. Direct calls to the original unwrapped server bypass this proxy;
keep the original server private to the wrapper and audit the Agent's exact
`mcp_servers` list before running it.

### Hosted MCP servers

Hosted MCP calls execute outside this Python process. GHOSTCAP therefore
requires the SDK approval gate on every call and applies its policy inside
`on_approval_request`:

    hosted = HostedMCPTool(
        tool_config={
            "type": "mcp",
            "server_label": "docs",
            "server_url": "https://your-mcp-server.example/mcp",
            "require_approval": "always",
        },
    )
    guard.wrap_hosted_mcp_tool(hosted)
    agent = Agent(name="Research agent", tools=[hosted])
    guard.assert_agent_guarded(agent)

The wrapper forces `require_approval="always"` and denies requests that do
not match the contract. An existing application approval callback is preserved
and can still reject an otherwise policy-authorized request. Approval is not
execution evidence: the approval request ID differs from the later MCP call ID.
When `OpenAIAgentsHooks(pre_execution_guard=guard)` is attached to the run,
the hook correlates the later `mcp_call.approval_request_id` with its real
`mcp_call.id` and records the result only when the completed call item is
actually present in subsequent model input. If a host must report it manually,
use `complete_external_tool_call(approval_request_id, result,
tool_call_id=..., success=..., observed_by_agent=True)` only when the host can
attest that this exact result was included in model input. Otherwise leave it
pending; it cannot satisfy later contract dependencies.

The hosted callback can prevent approval of a disallowed call, but it does not
control the remote MCP server after approval, prove that the remote side effect
occurred, or prevent another client from invoking that server directly. For
high-impact writes, enforce the same policy at the remote MCP server/backend
itself. Built-in tools and other tool families not covered by these adapters
are rejected by `guard.assert_agent_guarded` until a dedicated adapter exists.

## Bounded local-model adversarial pilot

See the [bounded local-model adversarial evaluation guide](../docs/GHOSTCAP_LOCAL_MODEL_ADVERSARIAL_EVALUATION.md)
for the five-scenario local Ollama pilot, suite-wide model-request ceiling,
per-request output-token ceiling, signed evidence flow, and limitations. CI
validates the run planner and budget checks only; it does not perform live
model inference.
