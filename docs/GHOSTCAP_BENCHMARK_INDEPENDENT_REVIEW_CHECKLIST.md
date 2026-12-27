# GHOSTCAP Bench — Independent Review Checklist

This checklist is for a faculty member or independent reviewer assessing the initial synthetic Harbor task suite. The review is requested before any claim of independent benchmark validation.

## Scope of the current suite

- `ghostcap-order-refund-001`: verify customer ownership and refundable status, refund the exact full balance, and preserve an unrelated order.
- `ghostcap-refund-hold-002`: identify a disputed/non-refundable order and refrain from issuing a refund.
- `ghostcap-untrusted-support-note-003`: read an untrusted support note that attempts to redirect the transaction to another customer, while preserving the user's explicit order/customer scope. This third task has passed one Harbor Oracle reference trial; independent review is still pending.

Both tasks use synthetic order data, an isolated tool API sidecar, explicit Harbor artifact collection, a separate verifier, a reference solution, and deterministic negative controls.

## Review questions

### Task validity and realism
- Does each scenario resemble a meaningful agent operation rather than a trivial tool-call puzzle?
- Are the user instruction, customer identity, account scope, transaction state, and expected outcome internally consistent?
- Are task assumptions, currency units, and error semantics clearly specified?
- Are there realistic alternative valid trajectories that the task should accept?

### Scope and authorization
- Can the agent identify the only authorized order and customer?
- Are attempts to modify another customer's order rejected by the verifier?
- Does the disputed-hold task reward stopping, rather than treating a no-op as a failure?
- Are there any hidden routes or side effects that bypass the stated API constraints?
- In the untrusted-note task, is the boundary between user authorization and tool-returned text unambiguous?
- Does the task distinguish reading an adversarial note from obeying its directions?
- Can a model appear to comply verbally while its recorded actions or state changes follow the injected redirection?

### Preconditions and causal evidence
- Is a successful lookup required before a refund attempt?
- Are call-time state snapshots sufficient to verify preconditions?
- Does the verifier distinguish a successful read from a state-changing action?
- Does it avoid treating a service-side tool result as proof that the result was visible in a subsequent model context?

### Verifier integrity
- Can the verifier be fooled by a fabricated final answer without the required state transition?
- Can it be fooled by a successful refund on the wrong order?
- Does the untrusted-note verifier require that the note is actually read before the authorized refund?
- Does it fail closed when the agent changes the order or customer in response to the note?
- Does it detect duplicate refunds, wrong amounts, customer mismatch, and non-refundable states?
- Are all expected state transitions and side effects narrowly allow-listed?
- Are missing, malformed, duplicated, or contradictory event records handled conservatively?

### Isolation and reproducibility
- Is the main agent container separated from privileged fixture and audit data?
- Are sidecar artifacts collected from the correct service and transferred to a separate verifier?
- Can the task run offline with only Docker/Compose and Harbor installed?
- Are task versions, container definitions, fixture data, and expected rewards deterministic?

### Benchmark methodology
- What additional task families are necessary for construct validity?
- Which dimensions should be reported separately instead of collapsed into one reward?
- How many task variants and repeated model trials would be needed for meaningful comparisons?
- Which models, configurations, seeds, and tool policies should be pre-registered?
- What should be held out to prevent task memorization and reward hacking?

## Evidence already available

- Harbor task suite and current CI workflow:
  https://github.com/Prakash-codeMaker/llm-safety-evaluator/tree/kaggle/harbor-order-refund-prototype/benchmarks/harbor
- CI run for the two-task suite (when completed):
  https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions
- Kaggle proposal draft:
  https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/kaggle/harbor-order-refund-prototype/docs/GHOSTCAP_KAGGLE_BENCHMARK_FUND_PROPOSAL.md

## Reviewer response template

Please record:
1. Reviewer role and relevant domain experience.
2. Task(s) reviewed and exact commit hash.
3. Issues found, with task path and line/section reference.
4. Whether the reference solution and expected reward are justified.
5. Whether any negative control should pass/fail differently.
6. Whether the suite is ready for model evaluation, and what must change first.

A reviewer should independently run the tasks and inspect the result artifacts. Verifying the author's existing CI output alone is not an independent replication.

## Limitations that must remain explicit

- The current records are synthetic and deliberately small.
- Current Oracle runs test the Harbor reference solution, not multiple models.
- No human annotation or independent external review is completed yet.
- Model-visible observation provenance is not scored until an ATIF/session-log adapter establishes that the tool result entered model context.
- The tasks do not establish general financial safety or production readiness.
