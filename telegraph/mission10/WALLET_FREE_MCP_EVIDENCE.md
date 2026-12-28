# GHOSTCAP — wallet-free Telegraph MCP evidence route

This route is separate from miner registration. It lets a signed-in Anjoman email/Google account make one paid Telegraph MCP request using an API key, without creating or managing a blockchain wallet or private key locally.

## How this works

- Sign in to Anjoman with email or Google.
- Claim Telegraph test USDC from Anjoman's own faucet and deposit it into the account from the website.
- Create an Anjoman API key. Its key mode pays from the account's escrow balance by default.
- The official Telegraph MCP server accepts `TELEGRAPH_API_KEY`; it does not need a wallet, gas or local signing.
- This workflow fixes payment to `escrow`, caps each ask at $0.01 and caps the MCP server's daily local allowance at $0.01. Before asking, it makes a free `telegraph_account` call and verifies that spendable balance and daily allowance can cover the one ask.

Official guides:
- API key setup: https://anjoman.ai/docs/using/api-keys
- MCP setup: https://anjoman.ai/docs/using/mcp-server
- Faucet: https://anjoman.ai/dashboard/faucet
- API keys: https://anjoman.ai/dashboard/api-keys

## One-time account setup

1. Sign in to Anjoman with email or Google: https://anjoman.ai/
2. Open the wallet menu and choose **Deposit**. On testnet, use the faucet at https://anjoman.ai/dashboard/faucet, then deposit the test USDC through the website. This is not real money.
3. Check that the account's **Available** balance is at least $0.01.
4. Open https://anjoman.ai/dashboard/api-keys and create a key. Name it `GHOSTCAP Mission 10 CI`. You can set an expiry if desired. Copy the key immediately; it is shown once and starts with `anjoman_` (legacy `tgk_` keys also work).
5. In the GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret**. Create `TELEGRAPH_API_KEY` and paste the key there. Never place the key in source files, issues, logs, artifacts or this chat. Do not paste it into a GitHub Actions log.

The API key cannot deposit, withdraw or create other keys; those actions must be done while signed in on the Anjoman website.

## Run the evidence workflow

After this workflow is merged to the default branch and the secret is installed:

1. Open GitHub Actions → **Telegraph account-backed MCP evidence**.
2. Select **Run workflow**.
3. The job calls `telegraph_account` for a read-only balance/limit check. If the spendable balance is below $0.01, or the daily cap has no room, the workflow stops before making a paid ask.
4. If the preflight is green, the job makes exactly one `telegraph_ask` for the canonical `TASK_EXECUTION_QUALITY_GENERAL` Intent with task/result parameters and a $0.01 max budget.
5. Download the artifact `ghostcap-telegraph-account-mcp-evidence` and add the result and receipt to the hackathon evidence pack.

The workflow is manual, not part of routine CI. It does not run paid requests on commits. Each manual run is independently capped at $0.01; do not dispatch it repeatedly.

## What this proves — and what it does not

It proves a genuine, account-backed MCP request to Telegraph for a Mission 10 task/result, including the returned response and payment accounting. It does not prove GHOSTCAP itself received the request: the network may route the request to a different provider. A GHOSTCAP-specific routed ask requires GHOSTCAP to be registered, independently validated and eligible for routing. It also does not prove miner activation, earnings, independent consuming groups or a ranking change.

## Still required for the Miner / Provider entry

- The GHOSTCAP miner-owner must sign the on-chain registration, or a relayer must submit the owner's EIP-712 signature. The bond is paid by the owner wallet. A relayer cannot replace that signature.
- The official Earn UI endpoint sandbox test remains outstanding. The documented validation endpoint currently responds HTTP 405; no sandbox pass is claimed.
- Once the miner is live and validated, make a genuine routed request to GHOSTCAP itself and capture its receipt/delivery metadata.
- Complete the 2–5 minute demo and official submission.

No wallet is created by this workflow, and no private key is requested or stored.
