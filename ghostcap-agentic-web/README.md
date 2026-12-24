# GHOSTCAP — Open Agentic Web demo

**GHOSTCAP** is an evidence-checking prototype for a browser-based AI agent that can request a synthetic refund. The site exposes explicit page-owned actions, checks them against a deterministic contract and requires a separate human confirmation before the irreversible demo action.

This is an alpha demonstration. It does not connect to a payment provider, customer database or external order-management system.

## What is implemented

- Browser-based agent runtime from the official [Open Agentic Web](https://github.com/cognizant-ai-labs/agentic-web) project, copied unchanged into `runtime/`.
- A site-owned synthetic order store with two fixtures.
- Four explicit actions: `get_refund_state`, `lookup_order`, `check_refund_contract`, and `execute_refund`.
- Deterministic checks for observed lookup, order existence, customer ownership, paid status, synthetic verification evidence, exact amount, duplicate status and action scope.
- An irreversible-action confirmation dialog controlled by the runtime.
- A receipt with a SHA-256 digest of the receipt payload. The digest is a change-detection aid, not a signed attestation or proof that an external payment occurred.
- Six deterministic scenarios: valid refund, wrong customer, over-refund, missing verification, duplicate refund and forbidden cancellation.
- A read-only public bridge for synthetic demo policy and sample fixture data. No write actions are shared with peer websites.

## Run locally

Requirements: Node.js 22 or newer.

```bash
npm run test
npm run build
node scripts/serve_site.mjs dist --port 8080
```

Open `http://127.0.0.1:8080/`.

The build first runs the official network builder and validator against `ghostcap_refunds.hocon`, then copies the generated public bundle and unchanged runtime into `dist/`.

## Use the browser agent

1. Open the GHOSTCAP site.
2. Expand **AI model settings** in the agent panel.
3. Choose a provider and add your own low-spend API key using the provider's settings flow. Do not put API keys in this repository, query strings or chat messages.
4. Ask the agent to inspect `ORD-1024` for `C-77`.
5. Ask it to check the full `₹499` refund contract.
6. Ask it to execute the synthetic refund. Review the separate confirmation dialog and confirm only if the displayed details are correct.

The agent uses the visitor's configured model and key in the browser. Provider availability, CORS and billing are controlled by the selected provider. No hosted GHOSTCAP inference endpoint is included.

## Deploy on Vercel

Import `Prakash-codeMaker/llm-safety-evaluator` and configure the project **Root Directory** as `ghostcap-agentic-web`.

Use:
- Build command: `npm run build`
- Output directory: `dist`
- Install command: `npm install`
- Node.js: 22

The included `vercel.json` adds CORS headers to public discovery files and the required restrictive Content Security Policy to `runtime/sandbox-worker.js`. Do not add `X-Frame-Options: DENY` or a frame-blocking CSP: the action bridge is designed to load in another agentic site's hidden frame.

## Official Stage 1 conformance evidence

The organizers' official `conformance/check_site.mjs` checker was run against the public deployment on December 24, 2026. **Result: PASS.** The check verified the published manifest and network files, the browser page and runtime, a grounded contract-check action, and the separate confirmation dialog before the irreversible synthetic refund.

The report used the checker's scripted model to drive the browser and skipped the separate real-provider request because `CONFORMANCE_OTARI_API_KEY` was not configured. Therefore this is an official Stage 1 PASS, but not evidence of a successful live-provider request.

- Workflow and report: [GitHub Actions run](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51640661630)
- Devpost submission draft: [DEVPOST_SUBMISSION.md](DEVPOST_SUBMISSION.md)

To reproduce the checker against a public deployment, run this from the official Open Agentic Web repository with Node.js 22+ and Chrome/Chromium:

```bash
node conformance/check_site.mjs https://YOUR-DEPLOYMENT.example/
```

The `--local-site` option is only for a site served on loopback (localhost/127.0.0.1), not a public URL. A real model request is optional for the check; without a conformance key, the checker reports that this request was skipped.

## Evidence boundaries and limitations

- All orders and state transitions exist only in browser memory and reset on page reload.
- The identity verification value is a synthetic fixture flag, not KYC or identity verification.
- Refunds are simulated; no money moves and no external API is contacted.
- The receipt digest is not a cryptographic signature, trusted timestamp or payment proof.
- The agent runtime observes browser actions and the site's own code. This demo is not a universal authorization layer and cannot prove or control side effects outside its instrumentation.
- The six scenario tests are hand-authored deterministic tests, not a live-model benchmark or independent validation study.
- The bridge publishes only synthetic read-only demo information. It does not accept cross-site refund requests.
- Future AGI Observe live trace capture is not yet validated in this website build. Do not claim a live Observe trace until a credentialed run has succeeded and the trace is visible.

## Upstream runtime

The browser runtime is sourced from the official [agentify-website skill](https://github.com/cognizant-ai-labs/agentic-web/tree/main/skills/agentify-website/runtime), copied without modifications. See `runtime/README.md` and `runtime/LICENSE.txt` for provenance and Apache-2.0 licensing. The corresponding official skill and [MVP specification](https://github.com/cognizant-ai-labs/agentic-web/blob/main/docs/worldwide_agentic_web_mvp_spec.md) describe the runtime and publishing contract.

## Local checks

```bash
npm test
npm run build
```

CI runs the same checks on pushes and pull requests touching this directory.
