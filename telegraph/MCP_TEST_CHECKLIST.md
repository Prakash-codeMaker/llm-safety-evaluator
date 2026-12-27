# Telegraph Mission 10 — MCP and one-shot API proof checklist

This repository includes a free MCP preflight and a separate, manually dispatched API-key runner. Neither stores credentials, and generated GHOSTCAP cases remain synthetic/unverified.

## 1. Free MCP preflight (already completed)

GitHub Actions run 51984811922 successfully started the official Telegraph MCP package and called the free Intent, Intent-search, and miner-discovery tools. It used no API key, no wallet, and no paid request.

Evidence: https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51984811922

## 2. Prepare a zero-real-money test balance

1. Sign in to [Anjoman](https://anjoman.ai).
2. Claim test USDC from the [Anjoman faucet](https://anjoman.ai/dashboard/faucet).
3. Deposit the test tokens into the account escrow through the Anjoman website.
4. Confirm the API Keys / Account & Billing page shows at least $0.01 of **Available** test balance.

API-key requests are paid from the account's escrow balance. There is no API-key free trial. Do not deposit real USDC for this experiment.

Official guide: https://anjoman.ai/docs/using/api-keys

## 3. Store the API key as a GitHub secret

1. Open the repository's **Settings → Secrets and variables → Actions**.
2. Create a repository secret named `TELEGRAPH_API_KEY`.
3. Paste the API key value directly into GitHub's secret form. Never paste it into chat, a source file, a workflow input, an issue, or a log.

The key is treated as a password and can spend the account's available balance.

## 4. Run exactly one capped testnet request

The PR adds `telegraph/run_api_key_one_shot.mjs` and `.github/workflows/telegraph-api-key-one-shot.yml`. The runner starts the pinned official `@telegraphprotocol/telegraph-protocol-mcp@2.4.4` server over stdio and invokes its `telegraph_ask` tool through the MCP SDK. It does not call the account's HTTP endpoint directly.

The workflow is manual-only. It requires the explicit input `YES_RUN_ONE_CAPPED_TESTNET_REQUEST`. It checks the read-only effective escrow balance, stops if the secret is missing or less than $0.01 is available, calls exactly one official MCP `telegraph_ask` with `TASK_EXECUTION_QUALITY_GENERAL` and `max_budget_usd: 0.01`, never retries the paid MCP tool call, and uploads redacted evidence. The server is configured with `TELEGRAPH_KEY_PAYMENT=escrow`, `TELEGRAPH_MAX_ASK_USD=0.01`, `TELEGRAPH_DAILY_LIMIT_USD=0.01`, and `TELEGRAPH_MAX_BUDGET_USDC=10000`.

**GitHub constraint:** a `workflow_dispatch` workflow must be present on the repository's default branch to be manually dispatched. This workflow is currently on PR #91's branch and becomes available after that PR is reviewed and merged. Do not rush the merge: the existing dependency audit has separately flagged the repository's Pillow dependency.

## 5. What the request evaluates

The MCP request identifies its input as a deterministic synthetic GHOSTCAP fixture, not a live production trace. The network call is real; the trace being judged is synthetic. It asks the Intent judge to assess tool-call arguments, interval correctness, causal order, model-visible result provenance, final state, and preservation of unrelated state.

A successful API response proves that a real paid Telegraph request ran; it does **not** turn the synthetic fixture into real-world telemetry, human annotation, or a qualified evaluation-pool contribution.

## 6. Evidence and claim rules

Keep the redacted Actions artifact, request/job ID, actual reported cost, timestamp, and answer. Never store the API key or any private wallet material in the artifact.

Do not upload generated rows as verified/human-authored, and do not claim that a paid request happened unless the API response and account spend record confirm it.

## Current status

- Free MCP preflight: completed successfully.
- One-shot runner and manual workflow: committed on PR #91's branch.
- API-key secret: not accessible to the GitHub connector; it has not been created or inspected by this workflow.
- Test USDC claim/deposit: not performed by this workflow.
- Paid request: not sent; real-money spend remains $0.
