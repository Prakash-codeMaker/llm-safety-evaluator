# FOSS Hack 2027 — GHOSTCAP partner problem-statement submission

**Prepared:** 2 January 2027  
**Submission posture:** select **“Submit problem statements only”**. Do not select the full Partner Project / organisation option unless the maintainer can commit to answering participant questions during 18–31 January, supporting contributors during 1–28 February, and reviewing submissions during 1–25 March 2027.  
**This is a preparation document, not a submitted form or an accepted partner listing.**

> **Important FOSS Hack AI-policy note:** this is an AI-assisted internal fact sheet, not text to paste into the partner form, an issue, a PR description or a message to organisers/maintainers. FOSS United's policy forbids AI-written issue descriptions and messages to organisers/maintainers. Use verified facts, personally write issue descriptions and maintainer/organiser messages, and verify every submission. For any AI-assisted February code, add the required root `AI_USAGE.md` and preserve actual prompts in `/prompts`.

## Official window and route

- FOSS Hack 2027 work period: 1–28 February 2027.
- Registration opens: 15 January 2027.
- Team registration closes: 15 February 2027.
- Final submission: 28 February 2027, 6:00 PM IST.
- Individual/solo participation is permitted.
- Eligibility stated by FOSS United: Indian national with valid bank account and PAN.
- Total prize pool: ₹5 lakh across tracks and problem statements; specific individual award amounts were not yet published.
- Partner problem-statement intake closes: 15 January 2027.

Official announcement: https://forum.fossunited.org/t/foss-hack-2027-is-coming-in-february-2027/9757  
Rules: https://www.fossunited.org/fosshack/rules  
Partner statement form: https://fossunited.org/fosshack/2026/partner-project-poc/new

## Project details

**Project name:** GHOSTCAP — Agentic AI Safety Evaluation Harness  
**Repository:** https://github.com/Prakash-codeMaker/llm-safety-evaluator  
**Licence:** Apache-2.0  
**Suggested track:** Open Software  
**Maintainer:** Prakash Chand Jain  
**Project status:** research-stage / alpha; no stable tagged release, customer pilot or independent security audit is claimed.

## Problem statement for the form

Tool-using AI agents can report that an action succeeded, and an execution trace can show that a tool was called, but neither alone proves that the intended change occurred in an external system. Evidence can be missing, partial, delayed, duplicated, replayed, mismatched or untrusted. Developers need deterministic ways to test whether an evaluator handles these cases correctly and refuses to turn uncertainty into a success claim.

GHOSTCAP is an Apache-2.0 Python project that evaluates tool-using agent runs against explicit task contracts and bounded evidence from configured systems of record. We are looking for contributors to build a versioned, synthetic, reproducible challenge suite for its PASS / FAIL / UNKNOWN semantics. The work should remain local-first and not require production credentials, live payments, paid model inference or customer data.

## Proposed problem statement

**Title:** Build a reproducible synthetic challenge suite for evidence integrity in tool-using AI agents.

**What contributors can build:**
1. A documented, versioned schema for synthetic traces and expected verdicts.
2. At least 20 test cases covering missing tool results, failed capture, duplicate/orphan events, reordered events, mismatched call IDs, replayed evidence, stale run identities, invalid observer receipts and ambiguous side-effect assertions.
3. An explanation for each case: what ambiguity or failure it models and why the expected verdict is PASS, FAIL or UNKNOWN.
4. A deterministic local command to run the suite without API keys, live services or paid inference.
5. A reproducibility report that records the exact commit, Python version, command, case count, results and limitations.

**Acceptance criteria:** all fixtures reproduce from a clean checkout; incomplete, ambiguous or untrusted evidence never becomes strict PASS; tests run on Python 3.10, 3.11 and 3.12; documentation clearly distinguishes synthetic test evidence from an independent security audit or production assurance.

**Out of scope:** production integrations, live cloud/payment/broker systems, customer data, credentials, paid API/model calls, universal side-effect monitoring, production readiness claims or security certification.

## Relevant issue and supporting material

- Independent reproduction call: https://github.com/Prakash-codeMaker/llm-safety-evaluator/issues/147
- Reviewer protocol: https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/grant/foss-united-maintainer-fellowship-draft/docs/grants/INDEPENDENT_REPRODUCTION_PLAN.md
- February execution plan: https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/grant/foss-united-maintainer-fellowship-draft/docs/grants/FOSS_HACK_2027_FEBRUARY_EXECUTION_PLAN.md
- Contribution guide: https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/main/CONTRIBUTING.md

## Maintainer commitments

For the **problem-statements-only** route, the maintainer can provide the public repository, scoped issue links and contribution instructions. Do not promise a dedicated 24/7 mentor/POC or formal code-review SLA. If FOSS United requires a named POC to be available for the full prep, event and review periods, choose not to claim that option unless the maintainer explicitly confirms availability.

## Important distinctions

- The FOSS Hack prize pool is a competition prize, not a project grant, stipend or guaranteed payment.
- Only work completed during February 2027 counts towards FOSS Hack evaluation; the repository's pre-existing code and CI history are context, not February deliverables.
- The partner-project listing, if accepted, does not imply prize eligibility or any grant approval.
- AI assistance may be used only with full understanding and attribution in accordance with FOSS Hack policy and the repository contribution guide.
