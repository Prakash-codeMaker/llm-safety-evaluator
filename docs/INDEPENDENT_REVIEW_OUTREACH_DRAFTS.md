# Independent Reviewer Outreach — Drafts Only

**Outreach status (30 December 2026):** One focused technical-review request was sent to Prof. Zeeshan Pervez at CYBRAI, followed by a short correction replacing a template signature placeholder. No response or review acceptance has been received. All other drafts below remain unsent. These messages request technical feedback, not endorsement or a full unpaid audit.

## Review target

- Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- Draft PR: https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137
- Immutable code review target: `1ed72c5a50304bbf56d91ef878aec2f1e3492391`
- Review package: [INDEPENDENT_REVIEW_PACKAGE.md](INDEPENDENT_REVIEW_PACKAGE.md)
- Last completed code-validation run: https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52755600057 (Python 3.10/3.11/3.12 and nine PostgreSQL observer tests passed; dependency audit failed on the known Pillow 13.0.0 / CVE-2026-137940 finding). The latest documentation-only head is undergoing its own CI.

## Candidate 1 — Prof. Zeeshan Pervez, CYBRAI, University of Wolverhampton

**Why this is a good fit:** CYBRAI's published work includes "Trustworthy Agentic AI for Cybersecurity Operations", with explicit emphasis on verifiability, auditability, human oversight, provenance logging, runtime monitors, and consequential actions. The centre also lists work on information security and privacy in autonomous AI agents.

**Public contact:** z.pervez@wlv.ac.uk  
**Official research page:** https://www.wlv.ac.uk/research/research-centres/centre-for-cyber-resilience-and-artificial-intelligence-cybrai-/

**Status:** Sent to `z.pervez@wlv.ac.uk` on 30 December 2026. A short follow-up in the same Gmail thread corrected the template placeholder in the sign-off. No reply or acceptance recorded yet. Gmail thread: `1a2c70af2f35e8ef`.

**Sent message:**

Subject: Focused review request: independent evidence for AI-agent tool actions

Dear Professor Pervez,

I am building GHOSTCAP, an open-source evaluator for consequential AI-agent tool actions.
Its PostgreSQL 16 sandbox runs a separate observer process with a SELECT-only database role and a distinct Ed25519 key; the observer reconciles trigger-maintained audit rows with authoritative order state before signing scoped receipts.
The prior PostgreSQL integration run and Python 3.10–3.12 test lanes passed, including fabricated lookup, over-refund, role-separation, replay, and receipt-tampering cases.
The latest branch adds a further check binding the scorer's final-state input to the observer's signed after-state digest; its CI run was queued at the time of outreach.
This remains an unmerged alpha prototype, not a production payment integration or safety certification.
Would you or a suitable CYBRAI colleague be open to a brief technical review of the trust boundary, coverage limits, and what the receipts actually prove?
Review target and materials: https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137
Detailed review package: https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/fix/independent-capture-provenance/docs/INDEPENDENT_REVIEW_PACKAGE.md

Kind regards,
Prakash Chand Jain



## Candidate 2 — Dr. Dominik Wermke, WSPR Lab, NC State (hold; no free-review outreach)

**Research relevance:** His public research includes AI/agent security, human-centered security, and software supply-chain practices. However, his published email instructions explicitly say not to draft or send unsolicited requests for free reviews of GitHub pull requests, software projects, or security models. They direct paid consulting inquiries to include scope, timeline, and budget; his stated rate starts at US$200/hour.

**Official profile:** https://dwermke.com/
**Email guidance:** https://dwermke.com/llms.txt

**Decision:** Do not send or prepare a free-review request to this researcher. A paid consultation would require a confirmed budget, defined scope, and availability approval. No budget has been approved, so this route is on hold.

## Candidate 2 — Trail of Bits Patch the Planet (best direct review route to check)

**Why it is relevant:** Trail of Bits says its Patch the Planet initiative works directly with open-source projects to find vulnerabilities, write patches, and improve resilience. Selected maintainers receive a week of dedicated security engineering and patches. The initiative says it is for projects the world depends on.

**Application page:** https://trailofbits.com/patch-the-planet/  
**Public contact:** contact@trailofbits.com

**Fit caveat:** GHOSTCAP is Apache-2.0 and is relevant to agentic security, but it currently has no production deployment, established downstream user, or critical-infrastructure dependency. It is not clear that it meets the programme's "software the world runs on" selection threshold. Do not overstate adoption. The prepared inquiry asks whether this early-stage security tooling project is eligible before a formal application is attempted.

**Draft inquiry (not sent):**

Subject: Patch the Planet eligibility question — GHOSTCAP agent-action evidence

Hello Trail of Bits team,

I maintain GHOSTCAP, an Apache-2.0 open-source tool for evaluating consequential AI-agent tool actions against explicit contracts. A new draft adds a separate-process PostgreSQL observer that verifies a bounded order/refund workflow against trigger-maintained audit records and signs scoped effect receipts.

The synthetic PostgreSQL 16 integration tests pass, including fabricated lookup, over-refund, replay, and tampered-receipt cases. The project is still alpha and does not yet have production adoption or downstream critical-infrastructure use.

Would a project at this stage be eligible for Patch the Planet, or does the programme require an established user/dependency footprint? I would rather confirm fit than overstate the project's maturity.

Review target and reproduction package: https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137

Thank you,  
[Your name]

## Candidate 3 — Trail of Bits paid Software Assurance / AI/ML Security

Trail of Bits publicly lists Software Assurance, Application Security, Cryptography, and AI/ML Security that covers deployed agent loops. Its public services page does not publish an engagement price. This is a formal paid route: ask for a minimum viable scoped quote focused on (1) observer/trigger trust boundary, (2) receipt/key verification, and (3) fail-closed scorer semantics. Do not assume a small or subsidized engagement is available.

**Contact page:** https://trailofbits.com/contact/

## OWASP Agentic Evidence — Collaboration note, not yet posted

The OWASP Agentic Evidence project is the closest technical peer discovered. Its current scope concerns evidence provenance, execution reconstruction, gaps, and trust labels. Its README says the project is in incubation and does not yet have a recorder, scenario runner, gap rules, or claim evaluator.

Relevant existing threads:
- https://github.com/OWASP/Agentic-Evidence/issues/33 — trust/channel assignment at the recorder ingest point.
- https://github.com/OWASP/Agentic-Evidence/issues/121 — signed pre-execution limits and enforcement receipts; active discussion distinguishes issuer attestation from independent event ordering.
- https://github.com/OWASP/Agentic-Evidence/issues/109 — bundle verification and the limitations of unsigned evidence.

**Proposed discussion text:**

I have a bounded PostgreSQL observer prototype that may be useful as a concrete research example for #121: it runs separately from the agent-facing app, uses a SELECT-only database role, reconciles before/after state against a trigger-maintained audit log, and signs a run/call-scoped receipt. The capture ledger signs the submitted trace separately, and the scorer refuses to let that ledger signature substitute for a missing or invalid observer receipt.

The current sandbox is synthetic and covers only `public.orders.*`; it does not establish production isolation or global side-effect completeness. Would a small mapping of this receipt to the current OWASP record/trust model be useful, or is there an existing research scope that should own it? I would not propose a schema change before maintainer scope confirmation.

**Do not post this as a new issue yet.** The existing issue #121 already covers nearby questions, and OWASP's contribution guide asks contributors to confirm scope before non-trivial work and to use an ADR before trust-model or schema changes.

## Contact sequence

1. Start with CYBRAI for the closest research fit on trustworthy, auditable agent actions.
2. Use WSPR/NC State as a second perspective on trust boundaries and how action evidence serves developers/auditors.
3. Ask the OWASP Agentic Evidence maintainers for interoperability direction through the existing #121 thread only after choosing to send the prepared note.
4. Treat Enclave's AI-audit credits as supplemental automated review, not independent human assurance.
5. Revisit OSTIF after there is demonstrable downstream adoption or critical-infrastructure use.

Only the CYBRAI review request and its signature correction have been sent. The Trail of Bits eligibility inquiry and any OWASP discussion remain unsent; no paid engagement or grant application has been made.
