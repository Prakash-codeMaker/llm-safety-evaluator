# Independent Reviewer Outreach — Drafts Only

**No messages have been sent.** These are short, specific requests for technical feedback, not requests for endorsement or a full unpaid audit.

## Review target

- Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- Draft PR: https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137
- Immutable code review target: `9e10a2b274b2539a3ae82606440e416d3d39de5c`
- Review package: [INDEPENDENT_REVIEW_PACKAGE.md](INDEPENDENT_REVIEW_PACKAGE.md)
- CI run: https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52753182235

## Candidate 1 — Prof. Zeeshan Pervez, CYBRAI, University of Wolverhampton

**Why this is a good fit:** CYBRAI's published work includes "Trustworthy Agentic AI for Cybersecurity Operations", with explicit emphasis on verifiability, auditability, human oversight, provenance logging, runtime monitors, and consequential actions. The centre also lists work on information security and privacy in autonomous AI agents.

**Public contact:** z.pervez@wlv.ac.uk  
**Official research page:** https://www.wlv.ac.uk/research/research-centres/centre-for-cyber-resilience-and-artificial-intelligence-cybrai-/

**Draft:**

Subject: A focused review request — independent evidence for agent tool actions

Dear Professor Pervez,

I have been building GHOSTCAP, an open-source evaluator for consequential AI-agent tool actions. I have added a separate-process PostgreSQL observer that checks database state against trigger-maintained audit records and signs scoped effect receipts with a key distinct from the agent and capture ledger.

The bounded PostgreSQL 16 sandbox now passes eight integration tests, including fabricated-result, over-refund, replay, and tampered-receipt cases. The implementation is still an unmerged alpha draft, not a production deployment or a safety certification.

Would you or a suitable member of CYBRAI be open to a brief technical review of the observer trust boundary and what its receipts do—and do not—prove? I have prepared a reproducible review package for one immutable commit.

Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137

Kind regards,  
[Your name]

## Candidate 2 — Dr. Dominik Wermke, WSPR Lab, NC State (hold; no free-review outreach)

**Research relevance:** His public research includes AI/agent security, human-centered security, and software supply-chain practices. However, his published email instructions explicitly say not to draft or send unsolicited requests for free reviews of GitHub pull requests, software projects, or security models. They direct paid consulting inquiries to include scope, timeline, and budget; his stated rate starts at US$200/hour.

**Official profile:** https://dwermke.com/
**Email guidance:** https://dwermke.com/llms.txt

**Decision:** Do not send or prepare a free-review request to this researcher. A paid consultation would require a confirmed budget, defined scope, and availability approval. No budget has been approved, so this route is on hold.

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

No contact has been initiated by this document.
