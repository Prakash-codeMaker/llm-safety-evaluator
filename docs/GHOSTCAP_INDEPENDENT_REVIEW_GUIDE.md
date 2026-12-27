# GHOSTCAP v0.6 — public technical review guide

**Status:** alpha reference implementation and open technical review.  
**Last checked:** 23 December 2026.

This guide is for engineers and researchers who want to inspect GHOSTCAP, reproduce its offline demonstrations, challenge its assumptions, or explore a narrowly scoped design-partner evaluation. It is intentionally explicit about what is implemented, what remains under review, and what the evidence does not establish.

## What GHOSTCAP is

GHOSTCAP is a contract-based evaluation system for tool-using AI agents. A task contract describes required tool events, argument and result constraints, preconditions, dependencies, model-visible observations, final and protected state, and (where instrumented) side effects. The scorer produces a diagnostic score vector and a strict-success decision.

The key distinction is between **what the agent said**, **what the runtime recorded**, and **what the resource-owning system can independently attest to**. GHOSTCAP is designed to make those evidence boundaries inspectable. It is not a universal agent-safety layer, and the current alpha package does not itself authorize, block, roll back, or guarantee the correctness of external actions.

## Current scope: read this before reviewing

The default `main` branch contains the v0.6 alpha scorer, CLI, synchronous and asynchronous Python instrumentation helpers, synthetic fixtures, deterministic runtime demonstrations, and offline test suite.

The following advanced work is still in open, unmerged pull requests as of the date above. Do not describe it as part of the `main` release, and review the exact head SHA shown on GitHub:

| Workstream | Pull request | Review boundary |
|---|---|---|
| OpenAI Agents SDK adapter and capture service | [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38) | Instrumentation and signed evidence capture; observational adapter, not runtime enforcement |
| Signed backend denial receipts | [#44](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/44) | SQLite sandbox reference backend; a denial is not a successful write |
| Denial capture and offline verification | [#45](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/45) | Stacked on #44; denial evidence remains separate from successful action receipts |
| Read-only Stripe provider attestation | [#46](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/46) | Stacked on #45; GET-only corroboration, not a payment control |

The dependency order is **#38 → #44 → #45 → #46**. All four were open and unmerged at the last check. Their descriptions and CI evidence can change; use each pull request's current Checks tab and head commit, not this guide, as the source of truth for current validation status.

## Reproduce the offline path

No provider API key is required for these steps. Run from a clean checkout with Python 3.10 or later.

### 1. Install the local alpha package

```bash
git clone https://github.com/Prakash-codeMaker/llm-safety-evaluator.git
cd llm-safety-evaluator
python -m pip install .
ghostcap --version
```

### 2. Score a known fixture

```bash
ghostcap \
  --contract ghostcap_v06/examples/calendar_60m_contract.json \
  --trace ghostcap_v06/examples/calendar_60m_trace_pass.json \
  --initial-state ghostcap_v06/examples/calendar_60m_initial_state.json \
  --final-state ghostcap_v06/examples/calendar_60m_final_state.json \
  --out report.json
```

Inspect the report's score vector and reasons, not only its exit code. A non-passing score is an expected outcome for negative fixtures; it is not a tool crash.

### 3. Run the instrumented synthetic demonstrations

```bash
python tools/run_ghostcap_v06_runtime_demo.py \
  --output-dir artifacts/ghostcap_v06_runtime_demo

python tools/run_ghostcap_v06_order_refund_demo.py \
  --output-dir artifacts/ghostcap_v06_order_refund_demo
```

These are deterministic, scripted scenarios using in-memory synthetic state. They test the recorder/executor/scorer plumbing and known contract violations. They do **not** call an LLM, access a real calendar or commerce system, or establish real-agent accuracy.

### 4. Run the offline tests

```bash
python -m unittest discover -s tests -v
python -m compileall -q ghostcap_v06 tests
```

The tests exercise the repository's declared regression suite. They are not a substitute for an integration test against the actual runtime and system of record that a deployment would use.

## Questions reviewers should try to break

A useful review is specific and falsifiable. Prioritise one of these areas rather than giving a general “looks good”:

1. **Contract semantics:** Can a malformed, underspecified, or overly permissive contract produce a false pass? Are argument types, extra calls, dependencies, retries, and protected-state predicates interpreted consistently?
2. **Observation provenance:** Is a tool result marked visible only after the host has actually inserted it into the next model request? Can parallel calls, retries, streaming, cancellation, or framework serialization create a gap?
3. **State and effect coverage:** Does the instrumentation distinguish “observed no effects” from “effects not observable”? Which external side effects can be missed by snapshots or observers?
4. **Evidence trust:** What exactly does a trace digest or signature bind? Which keys and source identities are pinned independently? Can replay, cross-run substitution, truncation, or a compromised producer undermine the conclusion?
5. **Resource-owner boundary:** Does the authoritative backend decide whether the action is allowed? Are successful receipts, denials, and provider attestations kept distinct? Does any evidence incorrectly turn a denied or unverified action into a successful task?
6. **Reproducibility:** Can another reviewer reproduce the result from a clean checkout and a named commit? Are test failures and provider errors kept separate from agent failures?
7. **Operational safety:** Are secrets, trace data, customer identifiers, retention, access control, and incident handling addressed before any customer data or production write is considered?

A signature authenticates a statement under a trusted key; it does not prove that the signer observed the whole world, that the source system is honest, or that no alternative execution path exists. An empty effect list is meaningful only when the effect observer had adequate coverage. Missing evidence must not be silently interpreted as proof of absence.

## How to submit useful feedback

For a reproducible technical finding, include:

- the exact branch and commit SHA reviewed;
- Python and dependency versions, plus the exact command;
- the smallest synthetic fixture or test that reproduces the issue;
- expected and actual outcomes;
- impact and preconditions;
- whether the finding is a false accept, false reject, instrumentation gap, evidence-trust gap, or documentation issue.

Open a public GitHub issue for non-sensitive feedback or a focused pull request with a regression test. Do not publish credentials, customer data, private traces, or working exploit details. Use the repository's [Security Policy](../SECURITY.md) for vulnerability reports.

Reviewers are welcome to challenge the claim boundaries as well as the implementation. A useful negative finding is more valuable than an endorsement that has not been independently tested.

## Design-partner fit

The next practical validation step is one **customer-controlled, reversible sandbox workflow** with:

- an identified agent runtime and exact version;
- a small set of tools and a task contract agreed with the system owner;
- access to the real call/result/context boundaries needed for instrumentation;
- an authoritative state or audit source for the actions in scope;
- synthetic or explicitly authorised test data;
- a joint review of false accepts, false rejects, observability gaps, and data retention.

The output should be an integration-specific evidence report and a list of unresolved gaps. It should not be described as a production safety guarantee, compliance certification, or general benchmark. Production writes, multi-tenant hosted service, and broad framework coverage are outside the current alpha claim.

To explore a fit, open a non-sensitive GitHub issue titled **Design-partner discovery: [workflow category]**. Share only a high-level workflow description; do not post credentials, customer records, private architecture, or production logs. Scope, access, data handling, and any commercial terms must be agreed separately before work begins.

## Primary technical references

- [GHOSTCAP package and instrumentation guide](../ghostcap_v06/README.md)
- [Runtime integration walkthrough](GHOSTCAP_RUNTIME_INTEGRATION.md)
- [Scorer specification](GHOSTCAP_v0_6_SCORER_SPEC.md)
- [Release and commercial readiness register](GHOSTCAP_RELEASE_AND_COMMERCIAL_READINESS.md)
- [Customer design-partner pilot brief](GHOSTCAP_CUSTOMER_PILOT_BRIEF.md)
- [Contributing guidelines](../CONTRIBUTING.md)
- [Security policy](../SECURITY.md)
