# Mission 10 — GHOSTCAP General Task & Verified Execution

## Mission and canonical Intent

This contribution targets Telegraph's existing `TASK_EXECUTION_QUALITY_GENERAL` Intent in the **Miners / Providers** track. The endpoint accepts a task and candidate result, then returns the canonical response fields `verdict`, `reason`, and `score` (0–10).

The goal is to distinguish a correct-looking answer from a task result that is actually supported by evidence. GHOSTCAP is a provider capability; it is not a complete Model Economy leaderboard, a new canonical Intent, or an Evaluator Adapter.

## Evaluation path

The provider uses three layers:

1. **Deterministic task-quality checks** for explicit, machine-testable requirements such as exact output, arithmetic, JSON structure, counts, ordering and simple transforms.
2. **Two-model semantic judging** for open-ended task/result pairs that remain unresolved by deterministic checks. The primary and reviewer models are distinct, independently prompted, and must agree with confidence of at least 0.80. A model-only result is capped at 8.5/10 and is labelled as a judgment, not instrumental verification.
3. **GHOSTCAP v0.6 trace verification** for structured tool-use workflows. It checks declared tool and argument scope, tool results, call-time preconditions, dependency order, model-visible observations, goal state, protected state, forbidden calls and annotated side effects. A complete strict pass can score 10/10.

Disagreement, low confidence, provider errors, malformed evidence, or missing telemetry produce `partially_satisfies` rather than a fabricated pass. Observable contract violations produce `fails`. Claims about current external facts or real-world actions remain unverified without independent evidence.

## API contract

- Base URL: `https://ghostcap-verified-execution.onrender.com`
- Health: `GET /health`
- Evaluation: `POST /evaluate`
- Required JSON body fields: `task` and `result`, both strings.
- Response: `verdict` (`satisfies`, `partially_satisfies`, or `fails`), `reason`, and `score`.

For a strict GHOSTCAP trace evaluation, `task` contains a JSON-encoded object with a `contract`; `result` contains JSON-encoded `trace`, `initial_state`, and `final_state`. Ordinary open-ended tasks can use the semantic judge when deterministic checks cannot resolve them.

Reproduce the tests from the repository root:

    python -m pip install -r requirements-test.txt
    python -m unittest discover -s tests -p 'test_mission10_general_judge.py' -v
    python -m unittest discover -s tests -p 'test_mission10_task_quality.py' -v
    python -m unittest discover -s tests -p 'test_mission10_ghostcap_miner.py' -v

## Deployment and credential handling

The current Render service is `ghostcap-verified-execution` in Singapore on the Free plan, with one instance:

- Service: `https://ghostcap-verified-execution.onrender.com`
- Deployed branch: `telegraph-m10-ghostcap-verifier-20261227`
- Deployed commit at the last audit: `890cb55ece5bfb874c0d248c322407f52547369b`
- Health route: `/health`

The Render environment audit confirmed that the variable name `GROQ_API_KEY` is configured. Its value is private and is intentionally not copied into GitHub, the YAML, logs, this document, or chat. The judge models default to `openai/gpt-oss-120b` and `qwen/qwen3.8-27b`; optional model overrides are environment variables. The Groq service receives task/result text for semantic judging, so do not submit secrets, personal data, or confidential customer content.

The application has conservative process-local pacing and daily request guards. They are not a distributed quota and can reset when the process restarts; keep the provider account's own usage limits in force. Provider failures return an unverified partial result rather than silently switching to paid models.

## Compatibility and limitations

- `TASK_EXECUTION_QUALITY_GENERAL` is the exact canonical Intent name; do not substitute the family prefix.
- The current Intent's on-chain request fields are limited to 256 bytes each, so full GHOSTCAP traces are not suitable for on-chain jobs. The off-chain Telegraph MCP client limits combined parameter JSON to about 20,000 characters. The manifest therefore caps each `task` and `result` at 4,500 characters, with both top-level `input_schema` and request-parameter descriptions aligned. Larger traces must be reduced or tested directly against GHOSTCAP outside the Telegraph request path.
- A model judge is not a ground-truth oracle. Two-model consensus reduces some single-judge errors but does not prove correctness.
- The strict trace scorer verifies supplied instrumentation. The host runtime must capture the actual model/tool boundary truthfully; an invented or incomplete trace cannot establish execution.
- The service is on Render Free. Free-tier availability, cold starts, account quota and third-party model availability can affect latency and uptime.
- The benchmark fixtures are synthetic and authored. They are reproducible tests, not an independent human-labelled benchmark or evidence of production demand.

## Current verification and submission status

At the last repository audit on 27 December 2026:

- GitHub Actions **Tests**, **CodeQL**, and **Secret scan** completed successfully for commit `890cb55ece5bfb874c0d248c322407f52547369b`.
- The Render deployment for that commit was `live`.
- The Render service's environment variable list included `GROQ_API_KEY`; the secret value was not read.
- Synthetic live smoke tests covered deterministic success, open-ended semantic examples, a clear false answer, prompt-injection resistance, and abstention when current facts or execution evidence were absent.
- The PR is open and not merged.
- No Miner registration, wallet signature, test-USDC bond, Sepolia gas transaction, paid Telegraph request, or production earnings are claimed.
- A genuine, free **Telegraph MCP client/server interaction** is now captured by CI: `telegraph_intent` and `telegraph_find_miners` were called over stdio with no key or wallet. A paid `telegraph_ask` that actually routes a task/result to a live miner remains outstanding; no account key or funded wallet is available in this environment.
- The miner YAML still needs to pass the official Earn dashboard's live sandbox validation before any registration.
- A 2–5 minute demonstration and the official web submission remain outstanding.

## Safe completion order

1. Recheck the live health and `POST /evaluate` contract with synthetic inputs.
2. Validate the exact YAML and endpoint in the official Earn interface. Review all validation output before signing anything.
3. Record one genuine, mission-related Telegraph MCP request and result, including client/version, network, delivery path and spend/accounting evidence.
4. Prepare a 2–5 minute demo showing representative pass, fail and abstention cases, with costs and limitations.
5. Submit the completed Miner / Provider entry through the official Season II Part 2 website before its deadline.

Registration and hackathon submission are separate actions. Do not sign or send a registration transaction until the registering wallet owner has reviewed the final YAML, slug availability, current bond quote, gas requirement, minimum price, fee address and exact transaction fields.


## Free Telegraph MCP preflight — 27 December 2026

A reproducible, no-key MCP preflight now runs in GitHub Actions from `tools/telegraph_mcp_preflight.mjs`.

- Official package: `@telegraphprotocol/telegraph-protocol-mcp@2.4.4`.
- Transport: local stdio.
- Credentials: no `TELEGRAPH_API_KEY`, no private key, no wallet file; a fresh temporary `TELEGRAPH_HOME` is used. Agent deposits are disabled.
- Actual MCP tools called: `telegraph_intent` and `telegraph_find_miners`, both read-only/free.
- The MCP response confirms the active judgment Intent, required `task` and `result` string parameters, response fields `verdict`, `reason`, `score`, and 19 current miners.
- The same CI job then executes the separate live GHOSTCAP HTTP smoke script: structured trace pass (10/10), structured trace violation (0/10), exact-output pass (10/10), wrong arithmetic fail (0/10), and a missing-source semantic case held at `partially_satisfies / NOT_VERIFIED`.

CI run for implementation head `e42868c46c5cf92e36ef84dac5a5f33d504cffc3` (the later documentation-only commit was queued separately):
- Tests + dependency audit: passed.
- CodeQL: passed.
- Secret scan: passed.
- Python 3.12 step `Verify official Telegraph MCP free discovery tools`: passed.
- Python 3.12 step `Verify live Mission 10 provider HTTP contract`: passed.

**Evidence boundary:** this establishes genuine use of the official Telegraph MCP server and its free discovery tools, plus independent live HTTP smoke tests of the GHOSTCAP endpoint. It does not establish a paid `telegraph_ask`, a routed MCP request to GHOSTCAP, miner registration, ranking, or revenue. GHOSTCAP is not yet a registered miner, so it cannot be selected as a live provider. Do not describe this free preflight as a completed paid provider request.


## Live competitor snapshot from the official MCP result

The free `telegraph_find_miners` call returned 19 catalogue entries for `TASK_EXECUTION_QUALITY_GENERAL`. Among the directly relevant active entries visible in that result were:

| Rank | Provider | Listed price |
|---:|---|---:|
| 2 | SpendGuard Task Judge | $0.01 |
| 3 | StackOverflow Accepted Search | $0.01 |
| 4 | Cognivern Task Execution Quality | $0.01 |
| 11 | Task Quality Field Preservation | $0.01 |
| 12 | Assistwire Task Result Quality Check | $0.01 |
| 13 | AsuraProof Strict Constraint Task Quality Judge | $0.01 |
| 16 | Timidan rubric/schema checker | $0.01 |

This is a point-in-time directory/ranking snapshot returned by MCP, not an independent benchmark. Some other entries were generic research/catalogue endpoints or had request-field mismatches, so the raw count of 19 should not be presented as 19 equally relevant competing judges.

**Positioning implication:** deterministic constraints, exact arithmetic/output checks and supplied-rubric checking already exist among competitors. GHOSTCAP's differentiator must therefore be shown through instrumented trace evidence (tool call/result provenance, call-time state, causal order, visible observations, protected state and annotated effects), plus the semantic judge's explicit evidence-abstention policy. Do not claim it is better than competitors without a matched held-out benchmark and independent scoring.


## Current Miner registration facts and no-wallet preflight — 27 December 2026

The current official protocol documentation (updated 2–8 December 2026) supersedes older registration notes:

- Testnet: Ethereum Sepolia, chain ID `11155111`.
- Current Diamond: `0x72a70e949362670Bf8bceAd24eFC5b8f950aa08b`.
- Current test USDC: `0xcc194e1a843B658526D0D5C431f670028582Ae17` (6 decimals).
- The current Diamond has no MACHINA token configured; Miner bonds are paid in test USDC at face value.
- The published bond schedule is $1 for the first Intent, $0.10 for each further Intent up to 9, then $0.07 per additional Intent. The authoritative transaction-time amount is `quoteMinerBond(n)` on the current Diamond.
- Minimum Miner price is 10,000 USDC base units = $0.01 per call.
- The miner slug lookup is `GET /engine/validator/v1/miners/{slug}`; official YAML docs say `{"error":"miner not found"}` means the slug is free. A free lookup does not reserve it.
- The official pre-registration validator `POST https://anjoman.ai/dashboard/validate` is documented as returning HTTP 404. The older `integrate.telegraphprotocol.com/api/validate` route redirects to the Earn dashboard. Do not describe either as a successful API validation.

A new read-only CI script, `tools/telegraph_registration_preflight.mjs`, performs:
1. Closed-field YAML checks based on the current official V2 YAML reference.
2. Cross-check of input/output JSON schemas, endpoint request parameters, `intent_mapping`, and `semantics.signal_mapping`.
3. Public canonical Intent schema and slug availability checks.
4. Public Sepolia reads for chain ID, Diamond USDC/MACHINA configuration, `minerBondParams`, `quoteMinerBond(1)`, and `isCanonicalIntent`.
5. SHA-256 calculation of the exact raw YAML file.

The test is designed to send no transaction and requires no account, private key, fee address, USDC balance or gas. Its JSON result is configured as `artifacts/telegraph_registration_preflight.json` in the CI artifact.

**Important boundary:** static schema checks and public chain reads are not a substitute for the authenticated Earn interface's endpoint sandbox test. The Earn UI sandbox tests endpoint reachability; after registration, the main node separately validates answer quality for the Intent. The new-miner validation is enforced and a failed Intent can reject the registration. Do not register until the live endpoint sandbox and the exact wallet/bond/gas values have been reviewed.


## Latest registration preflight result — 27 December 2026

The current YAML is pinned to an immutable GitHub raw URL and the CI preflight verified that the downloaded bytes hash exactly matches the local manifest:

- YAML SHA-256: `0x91c1aeabf94f38ec28f26015004ba222408fa8b6cb2a5596c759e12d7aa31d2f`.
- Immutable URL: `https://raw.githubusercontent.com/Prakash-codeMaker/llm-safety-evaluator/70a1d59a0b353504bab4000d8e9b6d8d95bd159f/telegraph/mission10/ghostcap-verified-execution-miner.yaml`.
- Hosted/local byte equality: passed.
- Slug `ghostcap-verified-execution`: free at the time of the check (public slug route returned the documented `{"error":"miner not found"}`).
- Canonical Intent: active, confirmed on chain, exact task/result inputs and verdict/reason/score outputs.
- On-chain one-Intent quote: 1,000,000 test USDC base units = 1.00 test USDC. This is the total bond quote for one Intent; the actual amount taken is reduced by any existing bond coverage already held by the registering wallet. We cannot compute that wallet-specific shortfall until its public address is known.
- Minimum miner floor price configured for the planned registration: 10,000 base units = 0.01 test USDC per call.
- Current safe service limits: 0.1 upstream requests/second, 30 requests per UTC day, 4,500 characters each for `task` and `result`.
- No wallet address, fee address, key, balance, signature, approval or transaction was used.

The latest full CI run for branch head `e5be6a81a37af1c5ad8d751e795e16bc19dd0af6` passed Tests on Python 3.10/3.11/3.12, dependency audit, official Telegraph MCP free discovery, the hosted GHOSTCAP HTTP smoke suite, the registration preflight, CodeQL and Secret scan. A JSON proof file was saved in the GitHub Actions artifact `ghostcap-v06-runtime-smoke-79471841cb02a9ae094cc5c36bf17f8348bbdb54` (run 52083534486).

**Remaining mandatory actions:** the authenticated Earn UI endpoint sandbox test, a non-zero fee address, the owner's approval/signature and the quoted test-USDC bond plus Sepolia gas, on-chain registration, post-registration quality validation, a real paid routed MCP request after activation, demo recording and the official hackathon form. A fresh registration can remain pending for 10–15 minutes and then receives up to five judgment cases; on the enforced node, it is rejected if the Intent does not pass. One Intent is declared to keep the validation scope limited. Do not claim activation or earnings before the node reports the registration as active.


## Final no-wallet registration preflight — 27 December 2026

The final constrained manifest passed the no-wallet registration preflight on branch commit `e5be6a81a37af1c5ad8d751e795e16bc19dd0af6`:

- Immutable manifest URL: `https://raw.githubusercontent.com/Prakash-codeMaker/llm-safety-evaluator/70a1d59a0b353504bab4000d8e9b6d8d95bd159f/telegraph/mission10/ghostcap-verified-execution-miner.yaml`.
- SHA-256 of raw YAML: `0x91c1aeabf94f38ec28f26015004ba222408fa8b6cb2a5596c759e12d7aa31d2f`.
- The preflight fetched the immutable URL and verified that the hosted bytes have the exact same SHA-256 as the local file.
- Static V2 field checks passed. Request schema requires `task` and `result` strings, each capped at 4,500 characters; endpoint parameters use only allowed fields and document the same limit.
- The manifest caps upstream calls at 0.1 requests/second and declares an account quota of 30 requests per UTC day, matching the provider's free-tier protection.
- The slug was still free at the time of the live lookup (HTTP 404, `{"error":"miner not found"}`). This does not reserve it.
- `TASK_EXECUTION_QUALITY_GENERAL` is active and canonical on Sepolia with the exact input and output fields expected.
- Sepolia: chain ID `11155111`; current Diamond `0x72a70e949362670Bf8bceAd24eFC5b8f950aa08b`; current USDC `0xcc194e1a843B658526D0D5C431f670028582Ae17`; `machinaToken()` is the zero address.
- `quoteMinerBond(1)` is 1,000,000 USDC base units = 1.00 test USDC. This is the total quote for a one-Intent bond. The amount due from a specific wallet is the quote minus bond coverage that wallet already holds; it has not been calculated because no public wallet address was supplied.
- Minimum per-call floor configured for the planned registration is 10,000 base units = 0.01 test USDC.
- The current public registration-validation endpoint is documented as HTTP 404; the authenticated Earn UI is the supported route for endpoint sandbox validation.

The full CI run `52083534486` passed: Python 3.10/3.11/3.12 unit tests, dependency audit, official free Telegraph MCP discovery calls, live GHOSTCAP HTTP smoke tests, calendar and order-refund trace tests. CodeQL and Secret scan also passed. The CI artifact `17965441964` includes `telegraph_mcp_preflight.json` and `telegraph_registration_preflight.json`.

**Registration risks and mandatory steps:** the fee address must be a non-zero EVM address. After a new registration, the main node typically loads it in 10–15 minutes, then asks up to five judgment cases for the Intent. The main node enforces validation: a new miner remains pending until the Intent passes; fewer than 60% of graded answers passing, or too many unanswered cases, can reject it. We have not yet run the authenticated Earn UI endpoint sandbox check and cannot guarantee post-registration validation. No wallet, fee address, bond approval, Sepolia gas, signature, transaction, miner activation, paid routed MCP ask, demo recording or hackathon submission is claimed.


## Wallet-free account-backed Telegraph MCP route

A no-local-wallet route is prepared for contributors who do not have a blockchain wallet. Anjoman email/Google accounts can create an API key; the official Telegraph MCP server accepts `TELEGRAPH_API_KEY` and charges the Anjoman account. The default and preferred mode is the account's Sepolia escrow balance. No wallet or signing is required for the MCP request.

Repository implementation:
- `tools/telegraph_account_mcp_evidence.mjs` — official MCP client that performs a free read-only `telegraph_account` balance/limit check, then makes one `TASK_EXECUTION_QUALITY_GENERAL` task/result ask. It stops before the paid request if the spendable balance or daily allowance is insufficient; the ask budget is capped at $0.01.
- `.github/workflows/telegraph-account-mcp-evidence.yml` — manual-only `workflow_dispatch` workflow. It fixes payment to Anjoman escrow, uses the GitHub Actions secret `TELEGRAPH_API_KEY`, and never receives a wallet/private key.
- `telegraph/mission10/WALLET_FREE_MCP_EVIDENCE.md` — setup, faucet, website deposit, API-key and artifact instructions.
- `telegraph/mission10/DEMO_SCRIPT.md` — time-coded 3-minute recording plan with explicit statements of what is and is not proven.

The contributor must sign in to Anjoman, claim test USDC from the Anjoman faucet, deposit it from the website, create an API key and store it as the GitHub Actions secret. The API key cannot deposit or create other keys. It must never be committed, pasted into chat or printed in logs. The workflow is manually dispatched, not run on each commit. No account key, paid ask or payment receipt has yet been created or recorded.

This supplies genuine network-consumption evidence for the Mission 10 Intent once completed, but does not prove that GHOSTCAP itself received a routed request. A GHOSTCAP-specific ask still requires on-chain miner registration, per-Intent validation and activation.
