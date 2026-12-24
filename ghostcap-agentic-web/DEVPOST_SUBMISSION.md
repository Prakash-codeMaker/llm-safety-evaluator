# GHOSTCAP — Devpost submission draft

> **Tagline:** Don't trust what an AI agent says it did. Verify the evidence of what it actually did.

## Project website

https://ghostcap-agentic-web-2027.vercel.app/

## Source code

https://github.com/Prakash-codeMaker/llm-safety-evaluator/tree/hackathons/open-agentic-web-2027/ghostcap-agentic-web

## Short description

GHOSTCAP is an evidence-verification layer for AI-agent transactions on the web. It gives a browser-based agent explicit website actions, evaluates proposed operations against deterministic site-owned rules, requires a separate human confirmation before an irreversible synthetic refund, and records the resulting state and a receipt digest.

## Inspiration

AI agents increasingly interact with websites through tools and browser interfaces. A message saying “done” is not evidence that the correct action happened. For actions involving money, accounts or orders, a system needs to check the evidence and arguments before execution, and make the outcome inspectable afterward.

GHOSTCAP explores this problem through a focused refund workflow: can a website independently validate the order, customer, amount, verification evidence and current state before an agent is allowed to request a refund?

## What it does

- Publishes an Open Agentic Web network manifest and a browser-loadable network definition.
- Runs the official agentify-website browser runtime, copied unchanged from the upstream Open Agentic Web project.
- Exposes four explicit site-owned actions: read refund state, look up an order, check the refund contract and execute a synthetic refund.
- Evaluates deterministic checks using the site's own order fixture and state, rather than asking the language model to decide whether the transaction is safe.
- Places a distinct human confirmation dialog in front of the irreversible execution action.
- Records the transaction outcome, verification results and a SHA-256 digest of the receipt payload.
- Includes six deterministic adversarial scenarios: valid refund, wrong customer, over-refund, missing verification, duplicate refund and forbidden cancellation.
- Provides a read-only public bridge for synthetic policy and sample data; peer websites cannot use it to write refund state.

## How it works

1. The agent reads the current synthetic refund state.
2. It looks up the order using the supplied order and customer identifiers.
3. The site checks the request against its contract: order existence, ownership, paid/refundable status, synthetic verification evidence, exact amount, duplicate state, action scope and observed state.
4. A failed or uncertain check prevents execution.
5. If the checks pass, the browser presents the exact proposed operation in a separate confirmation dialog.
6. After confirmation, the site updates only its in-memory synthetic fixture and records a receipt.

## What makes it different

GHOSTCAP separates language-model reasoning from transaction authorization. The model can interpret a request and call the site's actions, but the site's deterministic contract evaluator owns the decision to accept or reject the operation. A model response alone is never treated as proof of execution. Irreversible actions receive a separate human review.

## Built with

- Standard browser technologies: HTML, CSS and JavaScript
- The Open Agentic Web / agentify-website browser runtime
- HOCON network source and generated public JSON network definition
- Site-owned browser actions and deterministic contract evaluation
- Node.js tests and GitHub Actions
- Vercel static deployment

The upstream browser runtime is attributed in the source tree and retained under its upstream Apache-2.0 licence. GHOSTCAP's website, site actions, refund fixtures, contract checks, bridge and scenarios are the project-specific implementation.

## Testing and evidence

- **Project tests:** GitHub Actions run 4 completed successfully with 8 tests passing and 0 failures.
- **Official Stage 1 conformance:** The organizers' `conformance/check_site.mjs` checker was run against the public site in GitHub Actions on December 24, 2026. Result: **PASS**. It verified the public manifest and network files, browser page execution, grounded contract-check action, and the confirmation dialog for the irreversible refund action.
- **Important qualification:** The Stage 1 run used the checker's scripted model. It skipped the separate real-provider request because no `CONFORMANCE_OTARI_API_KEY` was configured. This result should not be described as a successful live-model/provider test.
- **Current public demo:** https://ghostcap-agentic-web-2027.vercel.app/
- **Official Stage 1 workflow and report:** https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51640661630

## What we learned

A robust agentic workflow needs more than a model instruction saying “be careful.” The website needs explicit capabilities, deterministic checks against its own source of truth, clear action boundaries, and visible human approval for irreversible operations. The browser runtime can make an agent usable, but the site's own execution layer must still enforce its rules.

## Limitations and honest boundaries

This is an alpha prototype and a controlled demonstration—not a payment product or a production authorization service.

- Orders and state transitions are synthetic, stored in browser memory and reset on page reload.
- No real customer database, KYC provider, payment processor or external order API is connected. No real money moves.
- The verification flag is a synthetic fixture, not real identity verification.
- The receipt digest is a change-detection aid, not a digital signature, trusted timestamp or proof of an external payment.
- The demo does not claim to control or prove side effects outside the actions it instruments.
- The public MCP facade is not implemented; the published manifest explicitly marks it unavailable.
- A real provider request has not yet been verified by the official checker.

## Demo video

**YouTube URL:** [Add the public YouTube URL after recording the browser walkthrough and your own explanation.]

The final video must be under two minutes, publicly visible on YouTube, show the working project in a browser, and include the entrant explaining the project.

## Screenshots

**Add one or more genuine screenshots from the live website before submitting.** Recommended captures:
1. Full GHOSTCAP landing page and execution workbench.
2. Contract evaluation showing the evidence checks.
3. Human confirmation dialog before the synthetic refund.
4. One blocked adversarial scenario and its receipt/timeline.


## Captured browser evidence

The companion GitHub Actions workflow uses headless Chrome to capture genuine browser screenshots of the full public site, the execution workbench and a blocked wrong-customer scenario. It uploads them with the Stage 1 JSON report as the `ghostcap-stage1-evidence` artifact. Download the screenshots from the latest successful [official conformance workflow run](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/ghostcap-stage1-conformance.yml). Review the captures and upload the PNGs directly to this Devpost entry.


## Recommended recording sequence (keep the final video under 2 minutes)

- **0:00–0:12 — Problem and product:** show the landing page and explain that an agent's “done” message is not proof.
- **0:12–0:28 — Evidence lookup:** in the workbench, keep the default synthetic order `ORD-1024`, customer `C-77`, amount `₹499`; click **Look up order**.
- **0:28–0:48 — Contract check:** click **Check contract** and show the evidence checks and PASS/FAIL decision.
- **0:48–1:06 — Human gate and receipt:** click **Execute synthetic refund**, show the separate confirmation dialog, confirm the synthetic action, then show the receipt and timeline.
- **1:06–1:24 — Failure case:** reset the sandbox, choose **Wrong customer**, and show that the request is blocked.
- **1:24–1:35 — Boundaries and close:** say plainly that this is a browser-only synthetic prototype and no real money or customer records are involved.

Record your own explanation (voice or on-camera) while capturing the browser. Do not use copyrighted background music or third-party footage. The rules require the entrant to explain the project and the public YouTube upload to be shorter than two minutes.
