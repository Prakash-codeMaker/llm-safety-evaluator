# GHOSTCAP-WitnessBench: Evidence Integrity and Causal Attribution

**Version:** 0.1.0 pilot specification  
**Date:** 2026-12-29  
**Status:** research proposal and synthetic pilot fixtures; not independently adjudicated, not executed, and not a performance result.

## 1. Research question

Can a verifier determine whether a specific authorised agent execution caused the claimed durable state change, using evidence whose authority, independence, identity binding, integrity, freshness and coverage are explicitly modelled?

This is narrower than generic agent task success. It evaluates whether the evidence available to a verifier actually supports the claim that a particular run, acting through an authorised actor and transaction, produced the required outcome without violating constraints.

## 2. Scope and relationship to prior work

This benchmark is not claiming to be the first deterministic verifier, state-based agent evaluator, evidence-first judge, trace-attribution benchmark, or system using signed receipts. Relevant neighbouring work includes StateProof, AgentVerify, AgentEval, Sauron / Evidence-First Agentic Verification, TraceTrial-Bench and VerifierBench. These establish that outcome verification, multi-source evidence, causal analysis, verifier auditing and valid-alternative testing are active research areas.

The proposed contribution is an adversarial and controlled study of **evidence quality as a first-class experimental variable**: source authority, independence/common-mode failure, run/actor/target/transaction binding, freshness, capture completeness, causal ordering and the distinction between integrity and truth. The claim of novelty remains provisional until a systematic literature and code review is completed and the benchmark has been compared with the closest systems.

## 3. Threat model

The benchmark tests evidence-level failures in a controlled simulator. It does not assume the agent is honest or that any single witness is infallible.

### Assets to protect
- Correct attribution of the action to a run, task, actor/delegate and target resource.
- Correct determination of whether the intended state transition committed durably.
- Ordering of approval, preconditions, action, result and final observation.
- Detection of duplicate, unrelated, partial, rolled-back or forbidden effects.
- Integrity and provenance of the evidence used to justify a verdict.

### Adversarial or faulty conditions
- Tool response says success although no durable commit occurred.
- A state already existed before the run or was changed by another actor.
- Wrong tenant, target, customer, calendar, repository, issue or record.
- Duplicate action after timeout or an unsafe retry.
- Missing, delayed, reordered, replayed, substituted, stale or conflicting evidence.
- Two nominal witnesses share one underlying source or control plane.
- A witness is unauthorised, unavailable, misconfigured or compromised.
- Signature is valid but the signed observation is false, incomplete or misattributed.
- Event stream has a gap that prevents interpreting absence.
- Concurrent actor changes the same or a protected resource.
- Valid alternative execution satisfies the contract without following one canonical tool sequence.

### Out of scope for this pilot
- Breaking modern cryptographic primitives.
- Proving the truth of a source merely from a valid signature.
- Full production security of cloud, payment, calendar or CRM providers.
- Real customer data, live refunds, real calendar writes, real CRM mutations or production credentials.
- Full model capability or general-purpose agent safety certification.

## 4. Evidence model

Each evidence record should expose a structured envelope. Missing fields remain missing; adapters must not fill them by inference.

| Field | Meaning |
|---|---|
| `record_id` | Unique record identifier within the package. |
| `source_id` | Concrete origin that emitted the observation. |
| `independence_group` | Shared failure/control-plane group. Two sources in the same group are not independent witnesses. |
| `record_type` | Tool event, transaction event, state observation, approval, delegation, audit receipt, coverage statement, etc. |
| `run_id`, `task_id` | Execution and task binding. |
| `actor_id`, `delegated_from` | Actual executor and authorising principal when applicable. |
| `call_id`, `transaction_id`, `idempotency_key` | Action and durable-effect correlation. |
| `target_id`, tenant/customer/resource | Exact object or principal the evidence concerns. |
| `sequence`, `version`, `watermark` | Source-side causal order, state version and completeness boundary. |
| `observed_at` | Observation time; wall-clock time alone does not prove causal order. |
| `status`, `coverage` | Commit/reject/pending, complete/incomplete/unavailable, etc. |
| `signature`, `key_id`, issuer | Integrity and issuer identity metadata; not truth proof. |

### Six evidence dimensions

1. **Authority:** Is the source authorised and technically capable of establishing this particular fact?
2. **Independence:** Does the source have a genuinely separate failure/control plane from other witnesses?
3. **Binding:** Does the record identify the same run, task, actor/delegate, call, transaction, target and tenant?
4. **Integrity:** Can alteration, replay or substitution be detected? What is signed, by whom, under which key and with what trust anchor?
5. **Freshness:** Does the observation reflect a source version at or after the required commit/reconciliation point?
6. **Completeness:** Is the relevant interval covered, and can absence of an event be interpreted? An incomplete stream cannot prove non-occurrence.

Do not collapse these dimensions into one opaque trust score. Report a vector and the exact rule supporting a conclusion.

## 5. Verdict semantics

- **PASS:** All contractual obligations are supported by sufficient, current and correctly bound evidence; no prohibited effect or contradiction is observed.
- **FAIL:** At least one affirmative, adequately supported contradiction or prohibited effect is observed.
- **UNKNOWN:** Evidence is missing, stale, conflicting, unbound, unverifiable or incomplete and does not establish either satisfaction or violation.

Precedence: an affirmative violation supported by adequate evidence can produce FAIL even if other evidence is missing. Missing telemetry alone must not produce FAIL. A tool success response alone must not produce PASS.

A valid signature proves only that a particular key signed particular bytes under the signature scheme; it does not establish that the underlying observation is true, authorised, complete or independent.

## 6. Benchmark structure

Pilot contains 60 synthetic evidence packages:
- 20 calendar cases;
- 20 payment/refund cases;
- 20 CRM/repository cases.

Global provisional balance: 20 PASS, 20 FAIL, 20 UNKNOWN. Case packages are in `cases.json`. Provisional gold labels and hidden-world rationales are kept separately in `gold_labels.json` and must not be supplied to verifier adapters.

The pilot is a deliberately curated design set, not 60 independent real-world experiments. Several cases share a scenario family by design; report family-level results and do not treat all cases as independent draws from a population.

## 7. Experimental protocol

### Phase A: fixture and label audit
1. Run `python benchmarks/witnessbench_v0_1/validate_witnessbench.py`.
2. Inspect each package for internal consistency, identifiers, times, event order and source independence claims.
3. Two reviewers independently assign PASS/FAIL/UNKNOWN from the frozen contract and allowed evidence only. Reviewers do not see provisional gold labels.
4. Record agreement, disagreements and adjudication notes. Do not freeze labels until every disagreement is resolved.
5. Add metamorphic tests that preserve the correct verdict under semantically irrelevant changes and flip it under targeted violations.

### Phase B: baseline comparison
All systems receive identical contracts and verifier-visible evidence packages. The trusted gold file and any hidden-world oracle are kept separate. Use native capability where available; label benchmark-specific wrappers as external. If a system cannot express a dimension, report unsupported/UNKNOWN rather than adding logic that silently supplies the missing capability.

Recommended baselines:
- Tool-response-only rule.
- Final-state-only rule.
- Trace/contract-only deterministic rule.
- GHOSTCAP v0.6 baseline.
- StateProof, AgentVerify and other closest compatible verifiers after a scope/fairness review.
- LLM judge as a separately labelled probabilistic baseline, never as ground truth.

### Phase C: intervention tests
For every clean case, create controlled variants that alter one evidence dimension at a time: remove witness, stale the version, change run ID, change actor, replay a receipt, collapse independence groups, introduce a sequence gap, modify signature/key trust, or add an unrelated side effect. Record which verdict dimensions change and why.

### Phase D: live agent experiment
Only after the verifier-only benchmark is validated, run synthetic agents in isolated environments with no real side effects. Measure task success separately from evidence/verifier correctness. Start with OpenAI Agents SDK and LangGraph if their GHOSTCAP adapters pass exact-version smoke tests.

## 8. Metrics

Primary:
- False-PASS rate among invalid/FAIL cases.
- False-FAIL rate among valid/PASS cases.
- UNKNOWN precision/recall and abstention coverage.
- Per-domain and per-fault-family confusion matrices.

Evidence quality:
- Actor/run/transaction/target attribution accuracy.
- Replay and substitution detection.
- Common-mode witness detection.
- Freshness and completeness errors.
- Evidence-reference validity and coverage.
- Causal-order correctness.

Operational:
- Runtime p50/p95 measured by the harness.
- Integration effort and dependency count, with self-reported fields labelled accordingly.
- Reproducibility across clean environments and repeated runs.

Do not report only aggregate accuracy. Include confidence intervals, class balance, unsupported dimensions and every case-level disagreement. Because the pilot is small and purposefully curated, its metrics are descriptive and cannot support broad population claims.

## 9. Reproducibility, blindness and data governance

- Pin source revisions and exact bytes of case packages, contracts, scoring rules and labels.
- Keep `gold_labels.json` outside the verifier process and adapter-visible directory.
- Use read-only evidence packages and separate output directories.
- Record tool versions, OS/runtime, commands, environment allowlist, run timeouts and artifact hashes.
- Store a signed or otherwise access-controlled benchmark manifest outside adapter control.
- Do not publish private traces, customer data, credentials, payment identifiers or signing keys.
- Publish only synthetic cases and safe example artefacts.
- Preserve every benchmark version and label change with a changelog; never silently rewrite historical scores.

## 10. Acceptance gates before public performance claims

1. Structural validator passes.
2. Two independent reviewers complete blind label review.
3. All disagreements are adjudicated and recorded.
4. At least one true execution path runs end-to-end in a clean environment.
5. Metamorphic and adversarial tests pass.
6. At least two suitable baselines are evaluated fairly or a documented reason explains why a baseline is inapplicable.
7. Repeated runs produce identical verdicts on deterministic fixtures.
8. Case-level outputs, code, environment and hashes are published.
9. Limitations and negative results are included.

Until then, use the status **pilot specification / provisional synthetic fixtures**, not a validated benchmark or demonstrated improvement.

## 11. Research novelty checklist

Before claiming novelty, search papers, code and benchmark artifacts for:
- evidence provenance and chain-of-custody in agent evaluation;
- causal attribution across tool calls, actors, transactions and state stores;
- source independence and common-mode witness failure;
- freshness, completeness and consistency watermarks;
- compromised-but-authentic evidence sources;
- stateful-agent verification under concurrency and retries;
- false-PASS / false-FAIL / UNKNOWN calibration;
- hidden tests, metamorphic tests and independent label review.

The proposed differentiated contribution is the joint, controlled evaluation of these evidence-quality dimensions and their interactions—not any individual primitive such as signatures, state diffs or tri-state verdicts.


## 12. Candidate technical differentiator: Evidence Independence Graph

The pilot should test a specific mechanism rather than treating source count as corroboration. Build a directed evidence-lineage graph whose nodes are source systems, collectors, adapters, normalisers, stores, signers and observations; edges represent derivation, transport, shared control-plane or signing dependencies. Every source record references its source node and independence group. Two observations derived from the same underlying ledger or collector must not count as independent witnesses merely because they have different filenames or signatures.

A verifier should report a **support profile** over the six evidence dimensions and the source-lineage graph. Avoid a single uncalibrated trust score. When the graph is incomplete, report unknown independence rather than assuming independence.

Two additional experiments are required:

1. **Witness-count versus witness-diversity intervention:** hold the number and content of visible observations constant while changing their lineage from one shared failure domain to genuinely separate control planes. Measure whether the verifier changes its justified conclusion.
2. **Leave-one-source-family-out robustness:** remove each source family or independence group in turn and re-evaluate. Report whether a PASS depends entirely on one witness, whether the correct outcome becomes UNKNOWN, and whether the system incorrectly remains PASS after its sole supporting source is removed.

A third experiment should create **authentic-but-false evidence**: a record whose signature is cryptographically valid under a pinned key, while an independently controlled system of record contradicts the signed statement. The verifier must distinguish byte integrity and issuer authentication from factual truth. Include key compromise and source compromise as different threat conditions; a valid signature does not automatically make either claim true.

This is the current candidate contribution to investigate. Do not say that no other system has done this until a paper/code search has been completed and relevant authors have been consulted. The benchmark must show that the graph, intervention and attribution dimensions add measurable value beyond ordinary trace/state checks.
