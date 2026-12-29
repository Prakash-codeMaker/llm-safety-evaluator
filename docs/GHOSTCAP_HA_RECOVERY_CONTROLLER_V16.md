# GHOSTCAP v1.6: Infrastructure Fencing and HA Recovery Controller

**Status:** provider-neutral orchestration reference and adapter contract.  
**Depends on:** the v1.5 PostgreSQL WAL observer, external evidence anchor, and evidence-boundary leadership epoch authorization.  
**Does not provide:** a concrete cloud/hypervisor/network/storage integration, autonomous HA daemon, or production certification.

## Why this layer exists

The v1.5 evidence-boundary epoch prevents a stale observer from committing receipts after a newer epoch has been authorized. It does not stop an isolated former PostgreSQL primary from accepting application writes. A database token is not a power fence, storage fence, network fence, or application traffic gate.

This controller turns failover into an ordered protocol. It requires independent evidence that the former primary is fenced before PostgreSQL promotion. It then requires the promoted candidate to remain write-blocked while the next GHOSTCAP epoch is issued. Only after that grant is validated may the independent write-traffic gate be opened.

## Enforced order

1. **Record recovery intent.** A stable request ID is the idempotency key for the complete attempt.
2. **Fence the former primary.** Each configured control is applied to the exact former target. Examples of control categories include compute power isolation, storage/write-path isolation, and network isolation. The deployment chooses the controls that cover every path capable of producing a protected write.
3. **Verify every fence against live provider state.** Cached operation responses or a successful API submission are not sufficient. Each adapter must query the provider and return a fresh, scope-bound proof. All proofs must be unexpired. The controller re-queries every fence after PostgreSQL promotion and again immediately before opening the write gate; an expired or no-longer-enforced fence blocks the next step.
4. **Promote the candidate with writes still blocked.** The PostgreSQL adapter must prove the exact candidate is primary and that application write traffic remains held closed.
5. **Issue the next GHOSTCAP leadership epoch.** The grant issuer receives digests of the fencing and promotion evidence. The controller verifies source ID, leader ID, exact successor epoch, active status, expiry and token hash. The bearer token is not stored in the audit event; delivery belongs in a secret manager.
6. **Open and verify the write gate.** Only the exact candidate target and authorized epoch may be opened.
7. **Record completion.** A completed result is returned only after a live verification of the opened write gate and durable audit append.

Any exception or failed/mismatched proof stops the sequence. If opening the candidate write gate was attempted, the controller invokes the gate's close operation and verifies closure before returning a blocked result; the blocked audit event records whether closure was confirmed. It then attempts to append a secret-free `recovery_blocked` event. The controller never automatically unfences the former primary. A partially completed attempt remains unavailable until an operator reconciles the provider state and resumes using the same idempotency key or issues a new reviewed recovery plan.

## Adapter contracts

The implementation is `integrations/source_observer/ha_recovery_controller.py`.

| Contract | Required behavior |
|---|---|
| `FencingAdapter` | Apply one required isolation control idempotently; re-query live provider state; bind proof to request, source, former leader, former target, control and next epoch |
| `PostgreSQLPromotionAdapter` | Promote the exact candidate; keep application writes blocked; independently verify role, system identity and closed write path |
| `LeadershipGrantIssuer` | Idempotently create the v1.5 evidence-store authorization only after verified fencing and promotion; deliver token via external secret manager |
| `WriteTrafficGate` | Open only the candidate's write path after grant issuance; independently verify target, leader and epoch; provide a close-and-verify path for uncertain/failed attempts |
| `RecoveryAuditSink` | Durable, append-only, ordered and tamper-evident ledger outside the former primary's failure domain; deduplicate event IDs and reject conflicting replays |

The fencing controls are named by deployment configuration. The controller will not invent a single universal set: a VM power-off alone may not fence storage credentials, alternate network paths, managed database endpoints, or other writers. Operators must map every way an old leader can create a protected write to one or more independently verified controls.

## Run the deterministic controller tests

The controller uses only the Python standard library and is compatible with Python 3.10+.

    python -m unittest tests.test_ghostcap_ha_recovery_controller -v

These tests use fake adapters. They verify sequencing, mismatch rejection, expiry, epoch validation, blocked promotion, grant validation, audit-start failure, and the rule that a failed gate never produces a completed result. They do not prove a real provider integration can fence a production topology.

## Deployment requirements before enabling automation

- Implement provider adapters with least-privilege credentials and independent live-state verification. Separate API submission success from proof that the target is actually fenced.
- Enumerate all old-primary write paths: compute, storage, database credentials, network routes, proxies, scheduled workers and any external writer.
- Use a promotion adapter that cannot expose writes as a side effect of promotion. The traffic-gate adapter must make close operations idempotent and must verify closure after ambiguous timeouts. Verify the write gate is closed before requesting the GHOSTCAP grant.
- Back the audit sink with an independently administered, durable, append-only or tamper-evident ledger. Retain provider operation IDs and proof digests; never store bearer tokens or private credentials.
- Ensure fences remain continuously enforced for the entire new leadership epoch; the controller re-verifies before grant issuance and before opening writes, but polling cannot replace a provider-enforced, non-revocable isolation guarantee.
- Make provider operations idempotent under the stable recovery request ID. Reconcile uncertain responses by querying live provider state before retrying.
- Deliver the new bearer token through a secret manager. The `credential_reference` returned by the issuer is a pointer, not the token.
- Exercise partition, delayed API response, stale provider cache, partial fence, promotion timeout, grant timeout, gate timeout, and controller process-death cases against the real deployment.
- Require human approval and a documented break-glass path until the complete deployment-specific test matrix and independent security review pass.

## Explicit safety boundary

The controller is an orchestration skeleton, not a fencing device. The fake tests are not infrastructure evidence. No AWS, Azure, GCP, Kubernetes, hypervisor, storage-array, PostgreSQL HA manager, secret manager, traffic router, or external audit provider is wired in by this change. Until those adapters are implemented, tested against the live topology, and operated under separate administrative control, the system must remain in manual failover mode. A successful v1.5 GHOSTCAP epoch check alone must never be described as split-brain prevention.
