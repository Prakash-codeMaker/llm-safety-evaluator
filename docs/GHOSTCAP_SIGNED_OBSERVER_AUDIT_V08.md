# GHOSTCAP signed observer audit v0.8.0

**Status:** experimental security hardening for the synthetic reference gateway.  
**Depends on:** GHOSTCAP v0.7.0 capture validation.  
**Cryptography:** Ed25519 signatures over canonical JSON event digests; SHA-256 hash chain.  
**Purpose:** authenticate gateway-generated evidence to a verifier that independently pins the observer public key and a per-run nonce.

## What v0.8 adds

### Gateway client authentication

The reference gateway now requires a high-entropy bearer token (GHOSTCAP_GATEWAY_TOKEN, at least 32 characters) for every state-changing or evidence-bearing /v1/* endpoint. The token is compared with hmac.compare_digest. /health remains public and returns service/version metadata only.

The test harness generates a fresh token for each gateway process and supplies it to the producer client and gateway through their process environments. Do not commit tokens or place them in command-line arguments. The loopback-only HTTP transport is not encrypted; this bearer-token guard is suitable only for local/CI reference testing. It is not a substitute for mTLS, access-controlled IPC, OS service identities, or a hardened production boundary.

### Ed25519 event signatures

The gateway process loads an Ed25519 private key from a PEM file specified by --signing-key-file (or GHOSTCAP_SIGNING_KEY_FILE). On POSIX systems the key file must have owner-only permissions (0600). The private key is held by the observer process and is never included in evidence.

Each of these records receives a signed event:
- model_request
- model_response
- tool_dispatch
- tool_result

A signed event contains the monotonically increasing sequence, event type, run ID, per-run nonce, full record payload, previous event hash, SHA-256 event hash, Ed25519 signature and public-key fingerprint (key_id).

The Ed25519 signature is calculated over the 32 raw bytes represented by the event hash. The verifier receives a raw 32-byte Ed25519 public key encoded as Base64 through its deployment trust policy. A key identifier in the evidence is not trusted as a trust anchor.

### Per-run replay binding

The producer supplies a fresh high-entropy run_nonce when it starts a run. The gateway fixes that nonce on the first model request and rejects a change during the run. The nonce is included in each signed event and in the evidence envelope.

The verifier must compare the evidence nonce to a separate expected nonce supplied out of band in its trust policy. A nonce copied only from the evidence itself is not sufficient. This is a run binding and replay-resistance input; it does not prove that the producer is honest. In a deployed architecture the verifier/controller should generate and retain the nonce independently.

### Hash-chain verification and record completeness

Events are chained from a fixed genesis hash (64 zeroes). Every event includes the previous event's hash. The verifier checks:
- exact sequence continuity starting at 1;
- run ID and out-of-band nonce binding;
- previous-hash continuity;
- canonical JSON SHA-256 digest;
- key fingerprint against the pinned public key;
- Ed25519 signature;
- exact coverage of the request, response, dispatch and result arrays by signed event payloads.

Missing, reordered, modified, duplicated, unrecognized, incorrectly signed, or incomplete audit evidence returns a non-passing signed-audit verdict. evaluate_capture_v08 requires the existing v0.7 capture verdict and the v0.8 signed-audit verifier to both pass.

## Local setup

Generate a dedicated Ed25519 private key and keep it out of the repository:

    mkdir -p .local
    openssl genpkey -algorithm ED25519 -out .local/observer-ed25519-private.pem
    chmod 600 .local/observer-ed25519-private.pem

Create a fresh gateway token and retain it in a local secret store or an ignored .env file:

    python -c "import secrets; print(secrets.token_urlsafe(48))"

Set these values in the gateway and producer environments:

- GHOSTCAP_SIGNING_KEY_FILE — private PEM file path.
- GHOSTCAP_GATEWAY_TOKEN — the shared bearer token.
- GHOSTCAP_OBSERVER_PUBLIC_KEY_B64 — raw public-key bytes encoded as Base64, pinned in verifier configuration, not loaded from evidence.

A public key can be derived from the private PEM with:

    python -c "import base64; from cryptography.hazmat.primitives import serialization; from cryptography.hazmat.primitives.serialization import load_pem_private_key; k=load_pem_private_key(open('.local/observer-ed25519-private.pem','rb').read(), password=None); print(base64.b64encode(k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode())"

Start the loopback-only gateway:

    python -m integrations.openai_agents_sdk_reference.gateway --host 127.0.0.1 --port 8765 --signing-key-file .local/observer-ed25519-private.pem

Then run the demo from a producer process with the same bearer token and the separately pinned public key:

    python -m integrations.openai_agents_sdk_reference.demo --gateway http://127.0.0.1:8765

The demo now reports a strict pass only when the v0.6 contract score, v0.7 capture consistency and v0.8 signed audit all pass.

## Security limits that remain

- The in-memory event chain is lost on gateway restart. There is no durable append-only/WORM archive, signed checkpoint export, trusted timestamp, or independent retention service.
- The loopback HTTP connection is not TLS-encrypted; local processes may observe traffic or secrets depending on OS permissions and host compromise.
- A compromised gateway process or stolen private key can forge events. The signature authenticates the signing key, not the truthfulness of an observer that has been compromised.
- The test verifier's public key and nonce must be distributed/pinned independently. If a producer can replace both trust policy and evidence, verification provides no protection.
- The hash chain is tamper-evident only relative to a trusted retained head/checkpoint. Replacing the whole event log and recomputing it with a compromised signing key is not detectable without an independently retained checkpoint.
- The synthetic gateway still observes only its own fixture state. It does not capture external email, calendar, filesystem, commerce, payment, distributed or provider-side effects.
- The model remains a deterministic stub at the SDK Model boundary, not a live provider or provider-wire observer.

## CI coverage

The v0.8 suites include:
- valid chain and exact record coverage;
- modified payload and signature failure;
- missing/reordered events and broken chain detection;
- wrong pinned public key;
- wrong out-of-band run nonce;
- missing record coverage;
- rejection of a public key supplied only in the evidence;
- missing and incorrect bearer tokens;
- signed-audit validation on the original SDK workflow and all four workflow families.

The original frozen v1 36-case experiment is left unchanged and remains a separate fixture-based baseline. v0.8 test results must not be presented as a new benchmark or external security audit.
