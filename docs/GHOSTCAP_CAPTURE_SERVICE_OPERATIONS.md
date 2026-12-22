# GHOSTCAP capture service operations

**Status:** optional alpha service; not a production-managed hosted control plane.

## Trust domains

Run the capture service on a separate host or isolated process boundary from the agent application. The agent app receives a per-run writer capability; the service keeps the Ed25519 private key and issues the run ID. The evaluator pins the public key and obtains the run ID from trusted run control.

Use three distinct credentials. The control-plane bearer token can create runs and inspect run status. A per-run writer capability can append events and seal only its own run. A separate evaluator/consumer bearer token can consume sealed evidence exactly once; it is not accepted for run creation, status, event writes or sealing. The agent process should not receive the consumer token. The evaluator should not receive the control-plane or run-writer tokens. Creating a run returns a random writer token scoped to that run. Store it in process memory or a protected secret store; do not put it in logs, traces, exceptions or client-visible metadata. A run token becomes invalid after evidence consumption. The control-plane and consumer tokens must be distinct random secrets of at least 32 characters.

## Host setup

Install:

```bash
python -m pip install ".[capture-service]"
```

On the capture host, create a dedicated key and private data directory:

```bash
umask 077
openssl genpkey -algorithm ED25519 -out capture-signing-key.pem
chmod 600 capture-signing-key.pem
openssl pkey -in capture-signing-key.pem -pubout -out capture-public-key.pem
mkdir -m 700 private-data
```

Start the service:

```bash
export GHOSTCAP_CAPTURE_SIGNING_KEY_FILE="$PWD/capture-signing-key.pem"
export GHOSTCAP_CAPTURE_KEY_ID="capture-prod-1"
export GHOSTCAP_CAPTURE_BEARER_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export GHOSTCAP_CAPTURE_CONSUMER_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
ghostcap-capture --database "$PWD/private-data/ghostcap-capture.sqlite3"
```

The default listener is `127.0.0.1:8765`. Keep it on loopback where possible. For a remote agent host, put it behind a TLS/mTLS reverse proxy on a private network and explicitly opt in with `--allow-remote-bind`. Never expose the built-in HTTP bearer-token listener directly to the public internet. The stdlib client rejects remote plain-HTTP URLs, URL-embedded credentials, query strings and fragments, and refuses redirects so bearer tokens are not forwarded to another endpoint. Plain HTTP is accepted only for loopback hosts.

The HTTP service enforces a 5 MiB request-body limit before JSON parsing, including requests without a trustworthy `Content-Length` header. Before routing, it rejects duplicate `Authorization`, `Content-Type`, `Content-Length` and `Transfer-Encoding` headers, rejects requests combining `Content-Length` and `Transfer-Encoding`, and accepts only unsigned decimal `Content-Length` values. For JSON media types and requests with no `Content-Type` header (which FastAPI may also interpret as JSON), it validates the original request bytes before FastAPI decoding. It rejects duplicate object keys at any nesting depth, non-standard JSON constants and excessively nested JSON so a last-key-wins parser cannot silently normalize ambiguous input. SQLite connections are explicitly closed after each operation. The SQLite database directory must be private (0700 or stricter), and the signing-key file must be 0600 or stricter on POSIX. The service restricts SQLite database file permissions, uses WAL mode and full synchronous commits, makes capture events and their lookup index append-only, protects run IDs/contracts/token hashes from mutation, permits only open → sealed → consumed state transitions, makes signed evidence immutable, and blocks run deletion through SQLite triggers. Contract/event/trace sizes and the number of events per run are bounded. Startup also rejects database paths that are symlinks or existing non-regular files and runs SQLite `quick_check` before applying schema migrations. A failed integrity check stops startup; the service does not run automatic repair or rewrite the database. For recovery, stop the service, preserve a byte-for-byte copy of the database and any `-wal`/`-shm` sidecars, and perform diagnostics on a separate copy. Do not delete sidecars or run repair against the only evidence copy. Restore from a known-good backup or use an operator-reviewed recovery procedure, then verify the recovered copy before restarting.

## Agent/evaluator flow

1. The agent creates a run using the control-plane token. The service returns a UUID run ID and scoped writer token.
2. The agent passes a `capture_event_sink` to `OpenAIAgentsHooks`. Stream model-turn input, tool-call and tool-result events to the run using the scoped token.
3. After `Runner.run`, call `await capture.seal_run_after_hooks(run_id, hooks)`. This preferred helper flushes diagnostics and refuses to seal if the flush fails or `hooks.instrumentation_errors` is non-empty. A `true` flush result means diagnostics were delivered, not that the run was clean. Cancellation during a hook or asynchronous sink is recorded and re-raised; do not swallow it and proceed with sealing.
4. The helper seals using the run-scoped token. The service derives `visible_before_turn`, validates call/result structure and signs the canonical trace and contract.
5. The separate evaluator process consumes using only the consumer token. This atomically changes the run from `sealed` to `consumed` before returning the evidence package. A second consume is rejected.
6. Evaluate the returned trace with the pinned public key and the separately retained `expected_run_id`. Never copy the expected ID from the untrusted envelope.

A lost response after consumption is not replayable; create a new run. The client keeps its run writer token in memory and clears it after a successful consume. Use `register_run_token(run_id, capture_token)` only when restoring a token from protected application storage.

## Signing-key rotation and revocation

The capture service loads one active Ed25519 private key and key ID at startup; this release does not provide hot reload or an online KMS/HSM integration. Treat rotation as a controlled deployment:

1. Generate a new Ed25519 key pair under the same private-file permissions as the current key. Assign a new, never-reused key ID (for example, `capture-prod-2`). Never overwrite the old key file.
2. Distribute the new public key to evaluator trust stores while retaining the old key. During the overlap, the verifier may accept both key IDs; the private key remains only on the signer host.
3. Restart or redeploy the signer with the new private-key file and key ID. Verify a newly generated signed test run using the new public key and the trusted run ID from the control plane.
4. Confirm that historical evidence signed by the old key still verifies under the overlap trust set. Retain the old public key for the required evidence-retention period.
5. To revoke a compromised or retired key, remove its key ID from every evaluator's trusted public-key map and deploy that trust-store change. Verification of signatures bearing the removed key ID must then fail closed. Record the revocation time and affected evidence range in the operator's incident log; the signature format itself does not encode revocation status or provide trusted timestamping.

Do not remove the old public key until the historical-evidence retention and incident-response requirements are satisfied. A verifier that still trusts a compromised key will continue to accept signatures that validate cryptographically under that key, so revocation is a trust-store deployment action, not merely a signer restart.

## Protocol invariants

- Run IDs are allocated by the service, not accepted from the caller.
- Event sequence numbers are allocated by the service. Caller-provided `seq` and `visible_before_turn` fields are rejected.
- Model-input events are accepted only for strictly increasing turns. An output ID may be declared only after its matching result has been captured.
- Tool calls must be associated with the latest captured model turn. Each call ID must be unique and have one later result.
- A run with a missing result, invalid ordering, non-JSON event, or instrumentation error cannot be sealed.
- Evidence can be consumed only once. Capture tokens are scoped to one run and invalidated after consumption.

## Remaining deployment work

This service does not yet provide an external KMS/HSM signer, per-user/tenant identity, per-run consumer scopes, rate limiting, encrypted database storage, backups/retention/deletion automation, monitoring, HA, or incident response. It is not yet a hardened internet-facing service. Rotate the control-plane token and use a separate random run writer capability for every capture. Redact authentication headers and create-run responses from proxy/access logs. The control-plane and consumer tokens are shared alpha service credentials; per-tenant identity and fine-grained consumer scopes remain future work. The service trusts the authenticated runtime adapter's event stream; if the agent process can fabricate events before forwarding them, the signed trace authenticates the forwarded stream, not the underlying real-world action. External action truth still requires an independently observable authoritative system or transaction/audit source.
