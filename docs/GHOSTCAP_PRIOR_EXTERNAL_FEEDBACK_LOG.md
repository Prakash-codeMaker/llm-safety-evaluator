# GHOSTCAP prior external feedback and maintainer response

**Prepared:** 26 December 2026  
**Purpose:** Evidence ledger for reviewers and funding applications  
**Privacy:** This summary anonymizes private correspondence. Reviewer names and email addresses are not republished. No reviewer endorsement is implied.

## Status at a glance

GHOSTCAP has received written technical feedback from external reviewers on earlier versions and narrower changes. That feedback has identified specific correctness and evidence-boundary problems and has informed follow-up code, tests and documentation.

This is **not** a formal security audit, penetration test, benchmark certification, approval of the current PR #38 head, or validation of production use. The current full PR #38 implementation and the proposed Kaggle benchmark expansion still need review by an independent person against their exact versions.

## Feedback set 1 — historical v0.5.2 scoring and task validity

An external evaluator reviewer examined the frozen v0.5.2 scorer, task definitions and archived traces. The reviewer identified:

- A confirmed false positive: the 60-minute calendar task accepted an episode that checked availability for one minute and created a one-minute event. The original assertion omitted duration.
- A separate precondition-scope ambiguity: a 60-minute event was created after a one-minute availability check. The reviewer recommended separating the historical score from the unresolved question rather than rewriting the published result.
- A constructed wrong-object read counterexample: an agent could inspect a different inventory object and still reach the expected terminal quantities.
- A task-variant confound where one paraphrase omitted a title that the scorer continued to require.
- Stronger negative-control and independent-replication requirements, including externally authored tasks, frozen acceptance criteria and blinded adjudication.

### Maintainer response

- Preserved the frozen v0.5.2 artifact and historical summary; did not rewrite the original score.
- Added a targeted post-release audit and regression work in [PR #34](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/34), distinguishing the observed false positive from a constructed counterfactual.
- Continued the v0.6 design with explicit argument/object scope, preconditions, dependency ordering, model-visible observation provenance and separate final-state assertions.
- Added a frozen v0.6 synthetic control pack with both known-good and adversarial cases, while documenting its small hand-authored nature and not-assessable cases.

The historical false positive remains part of the project's record and is not represented as a v0.6 result.

## Feedback set 2 — v0.6 evidence semantics and capture boundary

An external agent-evidence reviewer read the earlier PR #38 implementation and identified several weaknesses:

- Missing effect coverage could be interpreted as an empty effect list, making an absence claim stronger than the evidence supported.
- Calls outside the instrumented hook path could be absent from the recorded trace without a diagnostic; hosted MCP/tool paths needed an explicit support boundary.
- A signature authenticates the event stream received by the capture service, not producer-side completeness or the occurrence of a real-world effect.
- SDK agent metadata was not retained in the trace, limiting descriptive attribution.
- The passive evaluator and optional in-process pre-execution guard needed distinct descriptions and claims.

### Maintainer response

- Distinguished unavailable effect coverage from an explicitly observed empty effect set; contracts requiring effect annotations fail closed when coverage is unavailable.
- Added a fail-closed diagnostic for hosted MCP output observed without the configured guard, while documenting that this does not establish remote execution truth.
- Retained the SDK-reported agent name only as optional `agent_display_name` metadata in [PR #53](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/53); it is explicitly not an authenticated identity or principal.
- Clarified in code and review documentation that signatures authenticate post-ingestion integrity only, not producer honesty, pre-ingestion completeness or external effects.
- Kept the SDK adapter observational and the pre-execution guard as a separate in-process wrapper, not a hardened authorization boundary.

## Targeted follow-up regression feedback

A later external reproduction found that an SDK-provided `str` subclass (a string-backed enum used as an agent display name) passed the adapter hook but failed the strict JSON capture boundary. The plain-string case passed; the enum case caused a fail-closed diagnostic and prevented sealing.

The maintainer added a narrow normalization of the underlying text to an exact built-in string, preserved the strict JSON validator, and added regression coverage for the SDK hook, capture-event boundary, signed bundle path and label length behavior in PR #53. The maintainer asked the reviewer to rerun the minimal reproduction against the updated head. **That independent re-run is still pending; the maintainer's patch and CI are not a substitute for reviewer confirmation.**

## What this demonstrates—and what it does not

It demonstrates that external criticism has changed the implementation and that the maintainer has preserved historical evidence, recorded defects, added regression tests and documented claim boundaries.

It does not demonstrate that:
- all identified issues are closed to the satisfaction of the reviewers;
- the current PR #38 head has received a complete independent review;
- GHOSTCAP's capture service proves producer-side completeness or real external effects;
- the 16-case fixture pack is a representative benchmark or has independently adjudicated labels;
- the separate 18-run local Qwen3 diagnostic estimates false-accept rates;
- the proposed 24-task Kaggle benchmark has been built, independently authored or evaluated.

## Requested next review

The current independent review request is for an engineer/researcher who did not author the implementation to examine the exact current PR #38 head, use the companion [engineering review packet](GHOSTCAP_INDEPENDENT_ENGINEERING_REVIEW_PACKET.md) and [benchmark-methodology review brief](GHOSTCAP_BENCHMARK_INDEPENDENT_REVIEW_BRIEF.md), and report severity-ranked findings, reproductions, tested commit SHA, reviewed artifacts, conflicts and limitations.

No review fee, engagement, endorsement or certification has been accepted or promised.
