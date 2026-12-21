# GHOSTCAP product roadmap and release gates

**Reviewed:** 21 December 2026  
**Current package:** ghostcap-eval 0.6.0a1  
**Current posture:** alpha; no production safety or certification claim.

## Current foundation on main

Implemented on the default branch:
- deterministic task-contract scorer and diagnostic score vector;
- required-event cardinality, argument/result predicates, DAG dependencies and cross-event bindings;
- call-time state preconditions, goal/protected state and forbidden tools/effect paths;
- explicit result-visibility semantics and a thread-safe trace recorder;
- generic synchronous and asynchronous Python tool executors;
- CLI, strict JSON input handling and atomic report writes;
- calendar and synthetic order/refund scripted runtime demos;
- a live-model evaluation harness in dry-run-first mode;
- CI coverage and customer design-partner materials.

The previous main-branch baseline was 87 tests. The latest productization PR head passes 140 tests each on Python 3.10, 3.11 and 3.12 (two skipped per run); the pinned OpenAI Agents SDK 0.28.0 adapter has 25 passing tests. Dependency audit and CodeQL pass. The full-history Gitleaks scan passed over more than 400 commits with the three exact fixture allowlists; the separate PR-range scan passed over 30 commits.

The branch also adds opt-in detached Ed25519 trace provenance, binding the canonical trace and contract to a unique run ID and verifying against an independently configured public-key registry. The private signing key must remain inside a separate capture signer; signature verification cannot establish completeness or execution truth if that signer/runtime is compromised.

PR [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38) is ready for review. It adds the OpenAI Agents SDK RunHooks adapter and passes its pinned `openai-agents==0.28.0` CI job. The job verifies the hook base class and runs 25 adapter tests, including an SDK Runner/ScriptedModel cycle, strict argument parsing and fail-closed instrumentation reporting. This verifies the narrow local FunctionTool integration path at the SDK test-runtime level; live-model behavior and customer-runtime coverage remain separate gates. The PR is not yet merged.

## P0 — establish a trustworthy release candidate

1. **Gitleaks triage gate — passed.** The three historical findings were confirmed as synthetic/test fixtures. Exact rule + commit + path + line allowlists preserve the default detectors. The pinned 8.30.1 full-history scan passed over more than 400 commits; the PR-range scan passed over 30 commits. Never suppress an entire path, broad token pattern, or whole commit.
2. **Review the OpenAI Agents SDK adapter.** The PR branch has passed the full Python matrix, package install/CLI smoke test, dependency audit, CodeQL, PR-range secret scan and the 0.28.0 adapter tests. Complete independent review and then run a live-model or customer-approved sandbox validation before making broader runtime claims.
3. **Review evidence semantics.** Confirm function-call IDs, actual model input items, tool outputs, concurrent calls, failures, retries and context trimming against the pinned runtime. Any unsupported tool family or missing callback must produce an instrumentation gap, never an inferred pass.
4. **Protect existing research evidence.** Keep the historical v0.5.2 archive unchanged. Do not rewrite old traces to add fields that were never captured.

Exit criteria: PR checks green (passed); full-history Gitleaks scan green (passed); independent review approves event semantics; documented supported runtime/API versions; live-model/customer-runtime limitations remain explicit.

## P1 — first real runtime validation

1. Build a minimal, reproducible OpenAI Agents SDK sample using local FunctionTools and a reversible in-memory backend.
2. Capture one complete model/tool/model cycle and confirm that function-call output IDs in actual model input map to the recorded tool results.
3. Test success, wrong object, wrong argument, missing/unseen observation, duplicate write, precondition failure, protected-state mutation, tool exception and incomplete effect coverage.
4. Add an independently authored contract pack for one workflow, such as refunds or appointment changes.
5. Have a reviewer who did not author the contract inspect its meaning, expected outcomes, false accepts and false rejects.

Exit criteria: the same evidence package can be reproduced from a clean checkout; all deliberately constructed counterexamples fail for the declared reason; evidence coverage is explicit.

## P2 — design-partner pilot

- Recruit one team with a real tool-using workflow, sandbox and technical owner.
- Agree the workflow, data handling, exact task counts and success criteria before testing.
- Instrument the customer's actual runtime. The generic Python executor is not a substitute for a validated framework adapter.
- Keep writes inside the customer-controlled sandbox or replay system.
- Deliver contracts, reports, findings, instrumentation gaps and retest guidance.
- Obtain permission before using any customer result as a public case study.

Exit criteria: the customer can reproduce findings; a domain owner signs off contract semantics; false accepts and false rejects are documented; there is a clear decision about paid follow-on work.

## P3 — recurring developer product

Prioritise:
- CLI usability and stable machine-readable report schema;
- GitHub Actions integration with non-zero exit status on strict failures;
- version-to-version regression comparison;
- scenario packs with metadata, risk tags and expected outcomes;
- local artifact redaction and retention controls;
- framework adapters for the next most demanded runtime, selected from customer evidence rather than guesswork.

Do not build a hosted control plane until repeated customer usage shows that local CI and reports are insufficient.

## P4 — enterprise deployment

Only after validated demand:
- organisation and workspace isolation;
- SSO/MFA and granular roles;
- encrypted trace storage and customer-controlled keys where required;
- retention/deletion, audit logs, backups and incident response;
- private/VPC or customer-hosted deployment;
- quotas, billing, monitoring, support and contractual service commitments.

## Release and claims checklist

Before any stable release:
- [ ] Latest main-branch CI matrix is green.
- [x] Gitleaks full-history and PR-range scans, CodeQL and dependency audit are green with no unresolved findings.
- [ ] Package install tested from a clean environment.
- [ ] Optional framework integrations tested against exact pinned versions.
- [ ] Contract and trace schemas documented and versioned.
- [ ] False-accept / false-reject analysis completed for the release evidence.
- [ ] Privacy, retention and data-sensitivity guidance reviewed.
- [ ] Changelog, release notes and known limitations updated.
- [ ] Independent reviewer has examined evaluator and instrumentation semantics.

A green synthetic test suite proves the code paths exercised by those fixtures work; it does not prove that all production agent actions are safe.
