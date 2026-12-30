# GHOSTCAP external observer protocol v0.1

**Status:** Cryptographic event format and verifier implemented; unit and CLI tests added. Live Vercel microVM integration is blocked until the team's exhausted Hobby snapshot-storage quota is resolved.

## Security objective

Separate the agent's workspace from the process that records what happened. The agent must not receive the observer signing key, and it must not be able to rewrite already signed evidence. The trusted supervisor should collect events at the execution boundary, then sign a hash-linked event stream. A separate verifier checks the stream using a public key pinned outside the evidence bundle.

This protocol authenticates records emitted by the observer. It does not prove the observer was honest or that its instrumentation measured every relevant event. The trustworthiness of the signing process and the location of that process remain explicit security assumptions.

## Event envelope

Each JSONL record contains:

- schema version;
- run ID and monotonically increasing sequence number;
- event type and timezone-aware observation timestamp;
- a bounded JSON payload;
- the previous event's SHA-256 hash;
- the signing key ID;
- SHA-256 hash of the canonical event body;
- Ed25519 signature over the event hash.

The first event has sequence 0 and `previous_hash: null`. Every later event must reference the exact preceding event hash. Events must keep the same run ID and signer key ID; sequence numbers cannot have gaps or reorderings; timestamps cannot move backwards.

Canonical JSON uses sorted keys, compact separators, UTF-8 and rejects non-finite numeric values. Each event body is limited to 64 KiB. The CLI also limits the number of JSONL events.

## Trust boundary

Recommended deployment arrangement:

```text
                 TRUSTED CONTROL PLANE
        +--------------------------------------+
        | Supervisor / observer                |
        | - starts sandbox                     |
        | - captures command IDs, exit status  |
        | - hashes stdout/stderr and workspace |
        | - owns Ed25519 private signing key   |
        +------------------+-------------------+
                           |
                    signed event chain
                           |
                           v
        +--------------------------------------+
        | Remote collector / escrow            |
        | - verifies pinned public key         |
        | - checks sequence and hash links     |
        | - persists signed chain + receipt    |
        +--------------------------------------+

                 UNTRUSTED EXECUTION PLANE
        +--------------------------------------+
        | Firecracker microVM                  |
        | - model / agent process              |
        | - generated code and tools           |
        | - no observer private key            |
        | - deny-all or allowlisted egress     |
        +--------------------------------------+
```

The supervisor key must be stored outside the microVM (preferably a managed KMS/HSM or a dedicated secrets boundary). Never pass the private key, its secret-manager token, or a signing endpoint credential to the agent. The collector must receive its trusted public key from protected configuration, not from the evidence bundle being verified.

For first integration, event types may include:
- `sandbox.created` — provider session identity, image and region;
- `sandbox.policy` — egress/network policy hash and declared mode;
- `command.started` — command ID, executable/argument digest and working directory;
- `command.completed` — command ID, exit code, elapsed duration, stdout/stderr digests and byte counts;
- `workspace.manifested` — file inventory digest before or after execution;
- `sandbox.stopped` — stop reason and final snapshot/cleanup metadata.

Avoid putting raw secrets, API tokens, personal data or full command output into events. Hashes, byte lengths and allowlisted metadata should be preferred. Preserve raw evidence separately only when its retention is justified and protected.

## Implementation

- `evaluation/ghostcap_external_observer.py` — event-chain builder, key serialization, Ed25519 signing and pinned-public-key verification.
- `tools/verify_ghostcap_observer_chain.py` — JSONL verifier CLI. It requires `GHOSTCAP_OBSERVER_PUBLIC_KEY` and checks the workflow run ID when `GITHUB_RUN_ID` is set.
- `tests/test_ghostcap_external_observer.py` — chain integrity, tamper, key, ordering and size regression tests.
- `tests/test_ghostcap_external_observer_cli.py` — CLI verification and fail-closed tests.
- `requirements-evaluation.txt` — installs the maintained PyCA `cryptography` package for Ed25519 support.

Example use in a trusted supervisor (never in the sandbox):

```python
from evaluation.ghostcap_external_observer import (
    ObserverEventChain,
    load_private_key_b64,
)

# Load from a trusted secret manager at runtime. Do not log or serialize the key.
private_key = load_private_key_b64(secret_manager.read("ghostcap-observer-private-key"))
chain = ObserverEventChain(run_id="workflow-123", private_key=private_key)
chain.append("sandbox.created", {"session_id": "session-abc", "egress": "deny-all"})
chain.append("command.completed", {
    "command_id": "command-1",
    "exit_code": 0,
    "stdout_sha256": "...",
    "stderr_sha256": "...",
    "elapsed_ms": 412,
})
# Send chain.to_jsonl() to the remote collector over an authenticated supervisor channel.
```

Verify using a public key pinned in protected repository/environment configuration:

```bash
export GHOSTCAP_OBSERVER_PUBLIC_KEY='[base64 raw Ed25519 public key]'
python -m tools.verify_ghostcap_observer_chain \
  --events artifacts/observer-events.jsonl \
  --expected-run-id "$GITHUB_RUN_ID" \
  --out artifacts/observer-verification.json
```

Do not use the public key embedded in the same upload as the trust anchor. Publish the key ID and public key through a separately controlled, reviewed configuration change. Key rotation should publish a new key ID and an explicit validity window; verification should choose the key by a trusted run-time policy.

## Current verification and limitations

- The implementation rejects altered payloads, signatures, run IDs, key IDs, chain links, duplicate JSON keys, sequence gaps and invalid timestamps.
- The observer key is not present in the event format or agent artifact; only signatures and the key ID are.
- A passing chain authenticates event bytes under the configured key. It does not prove the supervisor observed all relevant host activity, that the event payloads are factually accurate, or that the private key was not compromised.
- A verifier cannot establish anti-rollback by checking one chain alone. The remote collector must persist run IDs and last-seen chain heads in durable storage and reject duplicate runs or stale sequence heads according to a defined policy.
- A signed chain stored in the same account as the worker is still not an independent trust root. Stronger assurance requires a separately administered collector and independently controlled signing identity.
- This repository has not yet run the protocol against an agent executing inside a live Vercel Sandbox microVM. The team's Vercel Hobby snapshot-storage quota prevented microVM creation during this implementation session. No live sandbox isolation result is claimed.

## Next integration gates

1. Resolve the Vercel Sandbox Hobby snapshot-storage quota; do not change billing or upgrade automatically.
2. Create the microVM in the target region with a short timeout, deny-all egress by default and no mounted secrets.
3. Run the coding agent inside the microVM; keep the supervisor and Ed25519 key outside.
4. Have the supervisor sign provider-observed command lifecycle and workspace-manifest events.
5. Verify the chain on a separate fresh runner with the public key pinned outside the evidence artifact.
6. Persist the signed chain and verifier receipt in the private evidence escrow, with anti-replay state in a separate collector.
7. Conduct tamper tests: alter one event, remove one event, reorder records, replay a prior run and attempt agent access to observer credentials. All must be rejected or blocked.

## Dependency provenance

The implementation uses PyCA `cryptography` 51.0.1 (released 4 December 2026) for Ed25519 primitives. See [PyPI release metadata](https://pypi.org/project/cryptography/51.0.1/).
