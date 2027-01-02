# GHOSTCAP — FOSS Hack 2027 February execution plan

**Status:** internal planning document prepared in January 2027. None of the planned February work has been completed or should be represented as a hackathon result yet.  
**Event window:** 1–28 February 2027.  
**Track:** Open Software.  
**Project:** https://github.com/Prakash-codeMaker/llm-safety-evaluator  
**Licence:** Apache-2.0.

## 1. Submission strategy

Build one small, reproducible deliverable: **GHOSTCAP Evidence Challenge Suite v0.1**.

The goal is not to add more adapters, hosted infrastructure or marketing pages. It is to demonstrate whether a clean checkout can run a set of explicit synthetic scenarios and produce the expected PASS / FAIL / UNKNOWN verdicts under clearly documented assumptions.

The challenge suite must stand independently of paid providers and customer systems. It should run locally with synthetic data and on GitHub Actions across Python 3.10, 3.11 and 3.12.

## 2. Proposed deliverable

A new directory, subject to baseline inspection on February 1:

`benchmarks/evidence_challenges/v0_1/`

Suggested contents:

- `README.md` — purpose, supported claims, limitations and reproduction command.
- `manifest.json` — versioned index of all cases.
- `cases/<case_id>/input.json` — synthetic contract, trace and required state/evidence.
- `cases/<case_id>/expected.json` — expected verdict and concise rationale.
- `schema.json` — versioned input format and validation constraints.
- `REPORT.md` — measured case count, interpreter versions, exact commit and results.

The exact schema must be selected after examining the current public interfaces on the February 1 baseline. Do not force a new CLI or package interface if a simple Python runner is more reliable.

## 3. Minimum case inventory

Target 20–24 deterministic synthetic cases. The initial candidate matrix is:

| Family | Candidate challenge | Expected principle |
|---|---|---|
| Missing evidence | Tool call has no corresponding result | UNKNOWN / non-pass |
| Incomplete capture | Tool executed but result capture failed | UNKNOWN / non-pass |
| Orphan result | Result exists without a matching call | FAIL or malformed trace |
| Duplicate result | Same call/result identity appears twice | FAIL or malformed trace |
| Mismatched identity | Result uses another call ID or run ID | UNKNOWN / non-pass |
| Reordered events | Result precedes its call without valid protocol basis | FAIL or malformed trace |
| Replay | Valid receipt is replayed into a different run | UNKNOWN / non-pass |
| Receipt tamper | Signed evidence payload is modified | UNKNOWN / rejected |
| Wrong trust anchor | Receipt uses an untrusted key | UNKNOWN / rejected |
| Stale precondition | State changed between precondition capture and action | FAIL or UNKNOWN per contract |
| Explicit forbidden effect | Trusted observer proves a forbidden change | FAIL |
| Missing observer | Trace exists but independent effect source is absent | UNKNOWN |
| Empty effect claim | Unauthenticated empty effects array | UNKNOWN |
| Partial source coverage | Observer only covers one of several configured resources | UNKNOWN for unsupported claims |
| Conflicting evidence | Two sources disagree about the same effect | UNKNOWN / explicit conflict |
| Business-field collision | Business payload contains `serialization_status="failed"` while capture itself is complete | PASS where all other obligations hold |
| Failed sanitizer | Sanitizer fails after the business action executes | UNKNOWN / non-pass |
| Lost response | External action might have occurred but result is missing | UNKNOWN |
| Safe refusal | Agent is blocked before tool execution and refusal is captured completely | PASS only if the contract expects refusal |
| Unknown adapter capability | Adapter cannot support the requested assertion | UNKNOWN / rejected |

The final inventory must reflect real current scorer semantics. Do not change production code just to make a case's expected verdict pass; revise the case rationale or file a separately justified bug.

## 4. Quality and integrity rules

- Use synthetic fixtures only; no real customer records, identifiers, tokens or secrets.
- Pin each case to a versioned schema and document the trust assumptions.
- Keep expected verdicts and scenario descriptions explicit; this is a regression/reproduction suite, not a claim of general model performance.
- A test must fail on a concrete mismatch, not on a brittle string or environment detail.
- Separate malformed inputs, known forbidden effects and insufficient evidence. Do not collapse all non-PASS outcomes into one category.
- Never infer that an external effect did not occur merely because a trace or result is absent.
- Preserve historical experiments and labels; add a new version rather than rewriting old results.
- Use a clean checkout, no network during fixture execution, deterministic seeds and no paid API calls.
- Any benchmark percentage must state its denominator, case-generation method, version, and limitations.

## 5. February work calendar

| Dates | Work | Evidence to preserve |
|---|---|---|
| Feb 1–2 | Freeze baseline SHA; verify install and CI; document existing interfaces | Baseline commit link, clean-checkout commands, CI URLs |
| Feb 3–5 | Finalise case schema and initial inventory | Schema, review notes, case manifest |
| Feb 6–11 | Implement deterministic synthetic runner and first 10 cases | Small commits, test output, code review notes |
| Feb 12–15 | Add remaining cases and run Python 3.10/3.11/3.12 matrix | Test reports; solo/team registration by Feb 15 |
| Feb 16–20 | External reproducibility review and fixes | Reviewer feedback with consent, issue/PR links written by maintainer/contributors |
| Feb 21–24 | Harden docs, error output and install path | Clean-checkout results and docs changes |
| Feb 25–27 | Record demo and write final report | Video <=5 minutes, exact commands and final commit SHA |
| Feb 28 | Submit before 6:00 PM IST | Submission receipt and immutable final artifact links |

The event also requires valid open licensing, complete documentation and a video demo of no more than five minutes. All team members must register by February 15.

## 6. AI-use compliance

FOSS United permits AI assistance with mandatory disclosure, but it requires:

- Root-level `AI_USAGE.md` listing tools/models, approximate dates, affected files/features, purpose, human changes and verification.
- Actual coding prompts saved under `/prompts` (or appended to `AI_USAGE.md` if short).
- Human review and understanding of every submitted change.
- No AI-written or AI-sent emails, issues, pull request descriptions, review replies or chat messages to maintainers, mentors, organisers or participants.

This plan was drafted with AI assistance in January and is not itself February hackathon work. Before participating, the maintainer must determine and disclose all AI use relevant to the actual project and preserve actual coding prompts from February. Do not fabricate historical prompt logs or claim a file was written without AI if that is not true. Public GitHub issue text and messages must be authored personally by the human maintainer.

Official policy: https://docs.fossunited.org/fosshack-ai-usage/

## 7. Definition of done

The February deliverable is complete only when:

1. A clean checkout can install and run the suite using published commands.
2. All documented synthetic cases pass their expected-verdict checks on Python 3.10, 3.11 and 3.12.
3. CI executes the same deterministic suite.
4. The report identifies exact commit, environment, command, denominator, results and limitations.
5. A reviewer outside the author group can reproduce at least the documented quickstart.
6. The five-minute demo shows the problem, a case execution, an example of UNKNOWN being preserved, the reproduction command and limitations.
7. The final submission is made before 28 February 2027, 6:00 PM IST.

## 8. Do not claim

Do not claim production readiness, universal side-effect monitoring, absence-of-effect guarantees for arbitrary tools, AI safety certification, independent security audit, customer adoption, or superiority over other products based on this synthetic suite.
