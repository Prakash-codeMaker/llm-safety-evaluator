# GHOSTCAP — wallet-free Telegraph MCP evidence route

This route is separate from miner registration. It allows a signed-in Anjoman email/Google account to make a genuine, paid Telegraph MCP request using an API key, without creating or managing a blockchain wallet in the local environment.

## Why this path works

- Anjoman API-key mode supports email, Google or wallet accounts. The Anjoman account pays for calls; the agent does not hold a wallet private key.
- Email/Google accounts have an Anjoman Solana address. In key mode, `TELEGRAPH_KEY_PAYMENT=solana` lets the account pay with USDC on Solana Devnet.
- Circle's faucet can send test USDC on Solana Devnet to that account-generated address; no SOL is needed for the faucet transfer.
- The official Telegraph MCP server supports API-key mode. This workflow uses version 2.4.4 and one mission-related `telegraph_ask`, capped at $0.01.

## One-time account setup

1. Sign in to Anjoman with email or Google: https://anjoman.ai/
2. In the wallet menu, copy the account's Solana address (this is part of the Anjoman account; it is not a personal wallet setup).
3. Open https://faucet.circle.com/, choose Solana Devnet, and request a small amount of test USDC for that address. Circle's faucet may apply its own eligibility/rate limits.
4. Open https://anjoman.ai/dashboard/api-keys and create an API key. Copy it immediately; it is shown only once.
5. In the GitHub repository, add an Actions secret named `TELEGRAPH_API_KEY` with that key. Do not put the key in source files, issues, logs or chat.

Alternatively, an Anjoman account may pay from its Sepolia escrow balance. In that case, choose `escrow` when dispatching the workflow and ensure the Anjoman account's escrow balance is funded.

## Run the evidence workflow

After this workflow is merged to the default branch and the secret is installed:

1. Open GitHub Actions → **Telegraph account-backed MCP evidence**.
2. Select **Run workflow**.
3. Choose `solana` for email/Google account-funded Solana Devnet payment, or `escrow` for a funded Sepolia escrow.
4. The job calls `telegraph_account` (read-only) and then makes exactly one `telegraph_ask` for `TASK_EXECUTION_QUALITY_GENERAL`. The max request budget and daily local cap are both $0.01.
5. Download the artifact `ghostcap-telegraph-account-mcp-evidence` and add the result/receipt to the hackathon evidence pack.

The workflow is manual, not part of routine CI. It will not run a paid request on every commit.

## What this proves — and what it does not

It proves a genuine, account-backed MCP request to Telegraph for a Mission 10 task/result. It does not prove that GHOSTCAP itself received the request: that requires GHOSTCAP to be registered and eligible for routing. It also does not prove miner registration, activation, earnings, independent consuming groups or a ranking change.

## Still required for the Miner / Provider entry

- The GHOSTCAP miner-owner must sign the on-chain registration, or a relayer must submit the miner-owner's EIP-712 signature. The bond is paid by the owner wallet. A relayer cannot replace that signature.
- The official Earn UI endpoint sandbox test remains outstanding. The public validation route is currently documented as unavailable (HTTP 405).
- Once the miner is live and validated, make at least one genuine routed request to GHOSTCAP itself and capture its receipt/delivery metadata.
- Complete the 2–5 minute demo and official submission.

No wallet is created by this workflow; no private key is requested or stored.
