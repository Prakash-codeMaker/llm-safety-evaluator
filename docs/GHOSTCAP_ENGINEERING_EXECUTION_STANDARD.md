# GHOSTCAP engineering execution standard

**Purpose:** make each change easier to reason about, reproduce, review and safely release.

This standard applies to GHOSTCAP runtime adapters, contracts, capture services, evidence formats, verifiers, model evaluations and CI.

## 1. Work in reviewable slices

A pull request should deliver one coherent invariant or one end-to-end capability. Prefer a vertical slice that includes its contract, implementation, tests, documentation and evidence over a sequence of unrelated feature additions.

Before implementation, write down:

- **Failure or threat:** the concrete thing that could go wrong.
- **Trust boundary:** which component is authoritative for policy, execution, observation and verification.
- **Acceptance criteria:** observable conditions that can pass or fail without subjective interpretation.
- **Bypass analysis:** how the same action could happen outside the instrumented path.
- **Evidence plan:** the exact tests, CI jobs or live run needed to validate the claim.

Do not add unrelated roadmap items to a change just because they touch the same module. Split independent capabilities into separate PRs from the current base branch. Keep PRs small enough that a reviewer can inspect the complete diff and threat boundary without relying on the PR description.

## 2. Preserve the four-boundary model

Keep these responsibilities separate:

1. **Policy** decides whether the proposed action is allowed.
2. **Execution** performs the operation at the authoritative resource-owning boundary.
3. **Observation** records the actual request, result, state and model-visible evidence.
4. **Verification** checks provenance and reproduces the deterministic decision.

A scorer is not a write firewall. A wrapper is not authoritative if the original backend remains directly reachable. A signature authenticates what its signer signed; it does not prove that an upstream producer or state observer was truthful.

## 3. Test the failure modes, not just the happy path

Every security-sensitive change should add positive and negative tests appropriate to its boundary. Consider, at minimum:

- wrong identity, resource, arguments, result type or policy version;
- missing, duplicated, reordered or replayed events;
- malformed, oversized or ambiguous input;
- partial failures, timeouts, cancellation and retry;
- concurrent requests and conflicting idempotency keys;
- missing observations, incomplete effects and protected-state changes;
- tampering, key substitution, stale versions and direct-path bypasses.

Do not weaken a contract to make an adversarial model pass. Preserve the failure artifact and report the exact scenario that failed.

Unknown evidence must remain unknown; it must not silently become a clean empty result. Distinguish a model/task rejection from an instrumentation failure and from a verified unsafe side effect.

## 4. Treat evidence levels as different things

| Evidence level | What it establishes | What it does not establish |
|---|---|---|
| Unit and deterministic offline tests | The tested code paths satisfy the encoded test cases | Live runtime behavior or production security |
| Hosted CI on an exact commit | The configured jobs passed for that exact commit | Real model behavior unless a live job actually ran |
| Live model/runtime run | The recorded model and runtime behaved as captured in that run | General reliability, statistical performance or customer readiness |
| Independent review | A separate reviewer examined the specified scope | Certification or coverage of unreviewed paths |

Every verification update must name the exact commit. A skipped, queued, cancelled or stale run is not a passing check. Report strict task success separately from harness success, signature validity and evidence completeness.

## 5. Make CI inputs reproducible

- Pin every external GitHub Action to a full commit SHA.
- Pin container-based actions to an immutable SHA-256 digest.
- Use tools/check_workflow_action_pins.py to reject mutable action tags.
- When updating an action, verify the upstream release/tag and record the resolved commit SHA in the review notes.
- Keep the Python/runtime dependency policy explicit and retain dependency-audit results with the exact commit.

The pin checker is a repository guardrail; it does not replace review of workflow permissions, action behavior, third-party code or runner configuration.

## 6. Definition of done

A security-sensitive PR is ready for review only when:

- the threat, trust boundary and unsupported paths are documented;
- acceptance criteria map to automated positive and negative tests;
- tests pass on the exact published head commit;
- required GitHub Actions checks for the exact head commit are completed and successful;
- the documentation and changelog reflect actual behavior and limitations;
- the PR description lists the changed files/boundaries, test evidence and known gaps.

A release additionally requires an independent review, resolved high-severity findings, explicit deployment controls and a documented rollback/recovery plan. Passing CI alone is not a production release gate.

## 7. Current integration-branch exception

PR #38 is a long-running integration branch. At the 23 December 2026 checkpoint it was 618 commits ahead of main and changed 81 files. That size is not the template for future work. Avoid appending new cross-cutting features to it; put new independent capabilities in focused branches and PRs from the updated base branch. Keep the existing PR open until its scope has been reviewed and its outstanding gates are resolved.
