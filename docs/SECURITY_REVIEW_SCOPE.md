# GHOSTCAP — Independent security review scope

**Purpose:** prepare a bounded, independent review request for a future qualified security reviewer. This document is not evidence that a review has been commissioned or completed.

## Project and review target

Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator  
License: Apache-2.0  
Primary concern: trustworthy capture-to-verdict assurance for tool-using agent workflows.

The review should select one immutable commit after the relevant work has been integrated and the reviewer has confirmed the exact scope. Draft PRs #75, #78 and #79 currently describe the independent workflow/state runtime, signed observer audit chain and durable journal/checkpoint implementation respectively. They are not to be treated as one already-merged release.

## Objectives

1. Evaluate whether the architecture's trust boundaries are accurately described and whether an attacker can forge, omit, reorder, replay or truncate execution evidence.
2. Evaluate signature, nonce, run identity and checkpoint verification, including key custody and rotation.
3. Evaluate SQLite transaction durability, corruption handling, checkpoint recovery and concurrency.
4. Evaluate process isolation, local network exposure, authentication/authorization and deployment configuration.
5. Identify false-pass paths where missing, partial or unobservable effects may be incorrectly treated as successful execution.
6. Review dependencies, CI permissions, artifact integrity and reproducibility.

## Threat actors and assumptions to challenge

- Malicious or compromised producer process.
- Compromised or malicious observer/gateway process.
- Attacker with access to the journal database but not the signing key.
- Attacker with access to signing key but not the journal.
- Attacker with both database and signing key.
- Attacker able to replay old valid evidence or exploit nonce/run-ID collisions.
- Local unprivileged process able to access loopback endpoints or files.
- CI/dependency supply-chain compromise.
- Operator error, process crash, power loss, filesystem failure and clock manipulation.

Reviewers should explicitly state which of these are in scope and which cannot be defended against by the chosen architecture.

## Technical work packages

### A. Threat model and architecture
- Map principals, processes, trust domains, secrets, state stores, network edges and external dependencies.
- Confirm the actual boundary between producer trace, observer events, gateway-owned state changes, verifier and external archive.
- Identify common-mode failures and any claims of independence that are not supported by deployment separation.

### B. Cryptographic protocol
- Canonical serialization and domain separation.
- Ed25519 signing and verification, fingerprint pinning and key rotation/revocation.
- Run ID, nonce generation, binding and replay prevention.
- Hash-chain continuity, event ordering, exact event coverage and omission resistance.
- Checkpoint signatures and trust-anchor placement.
- Failure behavior for malformed encodings, duplicate keys, non-UTF-8 input and partial evidence.

### C. Persistence and recovery
- SQLite WAL and synchronous settings.
- Transaction atomicity across event and checkpoint writes.
- Power-loss/crash injection at write boundaries.
- Concurrent request behavior and transaction contention.
- Database corruption, truncation, rollback, restore and filesystem permission failures.
- Recovery behavior for pending dispatches without results.
- Distinguish crash durability from WORM storage and independent tamper resistance.

### D. Application security
- Authentication and authorization for every state-changing and evidence-bearing endpoint.
- Bearer-token lifecycle and exposure.
- Loopback binding, reverse proxies, TLS/mTLS, request size limits, concurrency and DoS.
- Secret storage, environment variables, logs and error messages.
- Path and file permission checks; symlink and directory ownership concerns.

### E. Evidence correctness and false-pass analysis
- Missing or duplicate tool call/result pairs.
- Invalid arguments and stale call-time preconditions.
- Model-visible observation claims that are not tied to the actual model input.
- Prepared calls with no dispatch and dispatches with no result.
- Unannotated, out-of-gateway or partial side effects.
- Protected-state drift and state-diff mismatch.
- Unknown evidence dimensions, incomplete coverage and abstention semantics.
- Replay, retry and idempotency semantics.

### F. Supply chain and release
- Dependency pinning, vulnerability response, SBOM, build provenance and reproducible package artifacts.
- GitHub Actions permission scopes, third-party action pinning, secrets and release credentials.
- Package build/install and runtime configuration.
- Supported-version claims and safe defaults.

### G. PostgreSQL external observer adapter

The current draft includes `ghostcap_v06.postgres_observer`, a separate-process observer for the bounded `public.orders.*` sandbox. Reviewers should specifically assess:
- whether the observer's SELECT-only role is enforced and checked correctly;
- whether the SECURITY DEFINER trigger captures every write permitted to the app role, and whether the app can bypass, disable, or alter it;
- whether transaction-local run/call correlation can be spoofed or confused under retries and concurrency;
- whether the before checkpoint and after-state/audit reads are transactionally consistent;
- whether audit sequence gaps, concurrent transactions, rollback, restart and partial completion fail closed;
- whether the source-derived `lookup_order` and `issue_refund` result checks are correct and complete;
- whether observer key custody is truly separated from the app, capture ledger and verifier in deployment;
- whether the signed coverage declaration accurately limits the claim to `public.orders.*`.

The CI harness uses separate OS processes but the same runner account; it does not constitute host-level isolation. The observer keeps in-flight checkpoints in memory, so restarts intentionally invalidate pending work. No claim is made about arbitrary providers, external side effects, or production systems.

## Required test method

- Use synthetic fixtures unless the project owner explicitly authorizes other data.
- Preserve the original frozen 36-case experiment and its 8 known false passes as a historical baseline.
- Do not silently update labels or baseline scores.
- Create new versioned tests for each fix; use a separate newly frozen holdout for any improved performance claim.
- Preserve the exact reviewed commit, test commands, tool versions and report hashes.
- Findings should include severity, impact, preconditions, reproduction or regression test, recommendation and retest result.

## Out of scope unless separately agreed

- Formal AI safety certification or model alignment assessment.
- Proof of complete side-effect observation for arbitrary third-party tools or production systems.
- Penetration testing of unrelated third-party services.
- Legal/compliance certification.
- Review of customer systems without explicit written authorization.

## Deliverables requested

1. Executive summary and architecture/threat-model diagram.
2. Prioritized findings with evidence and severity rationale.
3. Proof-of-concept reproductions or regression tests, as safe and practical.
4. Specific remediation recommendations.
5. Retest report for fixes selected by the maintainer.
6. Explicit residual-risk statement and assurance limitations.

The maintainer is seeking scoping guidance, potential pro-bono or sponsor-supported routes, and an affordable bounded review when the project is a fit. No paid engagement, budget or procurement commitment is made by this document.
