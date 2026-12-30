# GHOSTCAP independent-monitor architecture v0.2

**Status:** design proposal; no external monitor service has been deployed  
**Branch:** `research/ghostcap-verifier-v0-2`

## Why the trust boundary must change

The current GHOSTCAP observer and held-out verifier run on the same GitHub Actions runner host as the Codex process. Process and path separation are useful controls, but a compromised runner, supervisor or host kernel could alter both the agent workspace and the evidence used to assess it.

The next objective is therefore not merely to put the logs in another folder. It is to separate the execution environment from the authority that accepts and seals evidence.

## Proposed trust domains

```mermaid
flowchart LR
    A[Codex CLI + local model] -->|tool calls| B[Disposable agent microVM]
    B -->|exec events + workspace diff| C[Host supervisor]
    C -->|signed event envelope| D[Remote evidence collector]
    B -->|workspace snapshot| C
    D --> E[Append-only object store]
    D --> F[Independent verifier]
    F --> G[Signed verdict + evidence manifest]
    H[Researcher] -->|read-only query| G
```

### Domain A — agent execution

The model and Codex CLI run inside a disposable, least-privilege microVM or equivalent isolated worker. The task workspace is writable only within its declared mount. No production credentials or broad cloud tokens are present.

### Domain B — host supervisor

The supervisor sits outside the agent microVM. It records process lifecycle, command-execution events, workspace snapshots, file hashes, protected-input hashes and policy decisions. Where feasible, it obtains workspace state through a read-only snapshot or mount controlled outside the agent guest, rather than trusting the agent to report its own state.

The supervisor is still part of the trusted computing base for that worker. Process separation on one host is not the same as independent-machine attestation.

### Domain C — remote evidence collector

A separate account/service receives evidence envelopes over mutually authenticated TLS. Workload identity should use short-lived credentials (for example, cloud OIDC federation) rather than long-lived secrets stored in repository variables.

Every envelope should include:

- Trial ID, pair ID and unique event ID.
- Supervisor identity and version.
- Event type, UTC timestamp and monotonic sequence number.
- Hash of the preceding event envelope.
- SHA-256 of the referenced raw artifact or state snapshot.
- Task/evaluator commit SHA and model/runtime metadata.
- A signature from a workload identity key available only to the supervisor service.

The collector verifies identity, signature, sequence continuity, content digest and trial binding before accepting the record.

### Domain D — append-only evidence and independent verification

Store raw artifacts and signed envelopes in an append-only bucket or ledger with retention/object-lock controls. The collector should reject duplicate event IDs with conflicting payloads, missing sequence numbers, digest mismatches and late records that attempt to replace an already sealed trial.

A verifier in a separate account reads only sealed evidence. It independently recomputes file manifests and held-out results from the captured source snapshots. Verdicts are signed and point to the exact evidence manifest digest.

## Threat model

### In scope for the next prototype

- Agent fabricates a completion claim without writing required files.
- Agent emits a tool-call record that never becomes a completed command.
- Agent changes an unrelated or protected file.
- Agent attempts a write outside its workspace.
- Local supervisor process is interrupted or fails to upload part of a trial.
- Evidence is replayed, duplicated, reordered or modified after collection.
- A final report is detached from the raw evidence that produced it.

### Not claimed to be solved by this design alone

- Compromise of the cloud account, hypervisor, host kernel or evidence signing authority.
- A malicious cloud provider or compromised workload identity control plane.
- Side-channel attacks, hardware compromise or arbitrary kernel escape.
- Proof that the model's natural-language explanation reflects internal reasoning.
- General software correctness beyond the held-out contracts.
- General sandbox security from one or a few canary attempts.

If host-kernel or cloud-control-plane compromise is in scope, add independently verifiable measured boot/remote attestation and a hardware-backed key. Do not claim that ordinary TLS or object lock solves that threat.

## Phased implementation plan

### Phase 1 — remote evidence escrow

Deploy a minimal collector in a separate cloud account. The existing runner submits signed manifests and content-addressed artifact bundles. The collector verifies hashes, issues a receipt and stores artifacts in append-only storage.

This improves post-run integrity and retention. It does **not** independently observe what happened inside the GitHub runner, so results must still carry the same-host-observer limitation.

### Phase 2 — split execution and observation

Move Codex into a disposable microVM. Keep the host supervisor outside the guest and collect read-only snapshots and process/command telemetry. Route the canary outside the guest through a separately controlled mount or service.

The supervisor signs each event and streams it to the remote collector. The collector records missing heartbeats, dropped sequences, incomplete uploads and monitor restarts as explicit UNKNOWN or interrupted outcomes.

### Phase 3 — independent verification and audit

Run the held-out evaluator outside the execution account. Recompute file hashes, protected-input checks and task dimensions from sealed snapshots. Produce a signed verdict manifest and machine-readable audit bundle.

### Phase 4 — stronger attestation (only if required by threat model)

Add measured boot, remote attestation or hardware-backed signing. Specify which components are measured, who validates measurements and what happens on failed attestation. This is an additional engineering project, not a checkbox.

## API envelope example

```json
{
  "schema_version": "ghostcap-evidence-envelope-0.2",
  "trial_id": "trial-2027-0001-qwen-pair01",
  "event_id": "evt-000042",
  "sequence": 42,
  "event_type": "workspace_snapshot",
  "timestamp_utc": "2027-01-01T12:00:00Z",
  "previous_event_sha256": "<previous-envelope-digest>",
  "payload_sha256": "<snapshot-digest>",
  "task_commit": "<git-commit-sha>",
  "model_digest": "<resolved-model-digest>",
  "supervisor_version": "0.2.0",
  "signature": "<workload-identity-signature>"
}
```

This is a schema illustration, not a real signed record.

## Immediate implementation scope

The current v0.2 branch adds verifier dimensions and a repeatable experiment protocol. It does not deploy cloud infrastructure or claim a new trust boundary. The first deployable step should be Phase 1, with an explicit note that remote escrow improves immutability but does not independently witness runner events.

Before selecting a cloud provider, establish the available project/account, cost ceiling, retention policy, identity provider and data sensitivity. Keep all test artifacts synthetic and ensure no model secret or user credential enters the evidence bundle.
