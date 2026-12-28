# Mission 10 entry readiness — GHOSTCAP

**Snapshot:** 27 December 2026 (Asia/Kolkata)  
**Official deadline:** 1 January 2027, 23:59 UTC  
**Status:** preparation in progress; no official Anjoman final entry is submitted.

This is a working gate sheet, not a claim of acceptance, award eligibility or prize probability.

## Best-fit route

Primary: **Miners / Providers**, using the existing GHOSTCAP `TASK_EXECUTION_QUALITY_GENERAL` implementation in [PR #93](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/93).

Potential secondary route: **Evaluation Pool Material**, only after candidate rows have adequate provenance and an owner-authorized signed upload. The current 26 candidate preference pairs are explicitly synthetic and unverified. Local validation proves format and internal consistency only; it does not establish independent truth or node admission.

Do not claim the native **Evaluator Adapter** track for the Python verifier. The current Anjoman evaluator format is a MiniCheck-DeBERTa-v3-Large `lora-v2` safetensors delta with a reward head and its own runnable endpoint. It must pass structural checks and beat the current module or foundation on hidden paired material. GHOSTCAP does not currently have that artifact.

## Evidence status

| Gate | Observed state | What is still needed |
|---|---|---|
| Provider implementation | Present in PR #93 | Independent review and final source freeze |
| Provider CI | Tests, CodeQL and secret scan green on inspected PR head `d02b99ab91aef798602c417c2c74643616763476` | Re-run after any code change |
| Live HTTP quality | PR documents 13/13 synthetic HTTP quality cases | Preserve report and disclose they are project tests |
| Free Telegraph MCP discovery | Previously documented as successful | Not a paid request and not a request routed to GHOSTCAP |
| Miner registration | Not registered | Owner-authorized registration/signature and required bond |
| Miner validation | Not completed | Supported Earn UI / node validation |
| Paid request routed to GHOSTCAP | Not completed | Active validated miner, genuine request, result and receipt/accounting |
| Evaluation-pool candidates | 26 synthetic/unverified rows; validator exists | Independent provenance/reference review, signature and upload; node readback |
| Evaluator adapter | No compatible `lora-v2` package | Train/export exact current format, pass endpoint and hidden competition |
| Collaboration | Benchmark brief added; outreach draft prepared | Recipient agrees, scope and attribution accepted |
| Demo | Demo script exists in provider docs | Record an inspectable 2–5 minute walkthrough |
| Final entry | Not submitted | Complete official Anjoman form with track-specific evidence |

## Official judging and entry requirements to plan around

The Mission 10 issue says the three tracks are independent and each requires its own qualifying evidence. GitHub `/claim`, `/progress` and `/submit` comments are coordination records, not the final hackathon entry or evaluation-pool upload.

A complete provider story needs a callable service for the exact live canonical Intent, active registration, meaningful test cases, measured results and paid request evidence. Direct diagnostics must be distinguished from ranked routing. The mission's overall completion criteria also ask for a useful consumer outcome from a supported paid request, with cost, latency and a reproducible failure case.

The mission issue also asks participants to:
- post meaningful `/progress` updates at least every 72 hours while a claim is active;
- provide at least three meaningful original progress updates on separate dates for the stated growth rubric;
- star the Bounties repository as an entry requirement;
- submit the final entry through the official Anjoman form by the deadline.

No official Mission 10 `/claim` or `/submit` comment is recorded for GHOSTCAP in this readiness sheet. Do not imply the repository PR or this document satisfies those gates.

## Collaboration proposal

A reviewable shared benchmark proposal is in [COLLABORATION_BENCHMARK_BRIEF.md](COLLABORATION_BENCHMARK_BRIEF.md). It proposes two clearly separated comparison conditions (text-only and evidence-enabled), a frozen oracle, held-out cases, complete/partial/incorrect/unanswerable outcomes, and reporting false passes, false fails, correct abstentions, coverage, latency and repeatability.

A collaboration email draft is prepared for Himanshu Kumar (`himanshu748`), whose public GitHub profile lists the contact address used in the draft and whose TraceJudge work targets `TASK_EXECUTION_QUALITY_GENERAL`. The draft has not been sent; no partnership is agreed. Any contributor keeps their own wallet, signature, credentials and upload under their own control.

## Next sequence

1. Send the collaborator request only after the user approves the addressed draft.
2. Freeze a minimal common-input benchmark and reference oracle with the collaborator; publish held-out results only after both systems are frozen.
3. Keep the GHOSTCAP provider track as the primary deliverable. Ask a partner with their own Anjoman access to help complete authenticated MCP and team-entry steps, without sharing wallet keys or signatures.
4. Record a genuine request, actual result, exact cost, latency and receipt/accounting evidence; separately prove whether it was routed to GHOSTCAP.
5. Record the walkthrough and assemble the official Anjoman entry before the deadline.

## Evidence boundaries

- Synthetic fixtures are not real-world validation data.
- A successful unit/HTTP test is not a Telegraph-routed request.
- A free catalogue/schema call is not a paid consumer request.
- A generic paid request to another miner is not proof that GHOSTCAP received demand.
- A submitted row is not necessarily admitted; admission is not the same as canonical adapter promotion.
- A team discussion, PR comment or GitHub progress note is not a final Anjoman entry.
- Testnet purchases and balances are not production revenue.
