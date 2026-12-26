# Telegraph Mission 10 — MCP proof checklist

This checklist is for the human participant to complete in a supported local MCP client. The repository/PR cannot run a local MCP client on the participant's machine, and no API key or wallet is stored here.

## 1. Connect the supported MCP integration

1. Sign in to Anjoman.
2. Open https://anjoman.ai/dashboard/integrations.
3. Under **MCP server**, choose **Add Telegraph** for the supported client you actually use (VS Code, Cursor, Goose, Claude Desktop, Claude Code, Continue, Hermes, etc.).
4. The current server needs Node.js 20 or later. The current docs say the generated key starts with `anjoman_`; keep it private and never put it in Git.
5. Use the **testnet** network. The default `TELEGRAPH_URL` in the current server is `https://devnode.telegraphprotocol.com`.

Official guides:
- https://anjoman.ai/docs/using/mcp-server
- https://anjoman.ai/docs/using/api-keys

## 2. Fund only with testnet faucet tokens

Open https://anjoman.ai/dashboard/faucet while signed in and claim test USDC (the faucet is limited to one claim per account per 24 hours). Testnet funds have no real-money value. Do not deposit real USDC for this test.

The paid ask normally costs about $0.01 per miner whose answer is used. In the MCP server configuration, use a single-miner cap:

```json
{
  "TELEGRAPH_MAX_ASK_USD": "0.01",
  "TELEGRAPH_DAILY_LIMIT_USD": "0.01",
  "TELEGRAPH_MAX_BUDGET_USDC": "10000",
  "TELEGRAPH_URL": "https://devnode.telegraphprotocol.com"
}
```

The server interprets `TELEGRAPH_MAX_BUDGET_USDC` in micro-USDC; 10,000 = $0.01. This sets both a one-ask cap and a one-day cap at $0.01. If the selected miner costs more than that, the request should fail rather than exceed the cap. Never remove the cap to force a request through.

## 3. Inspect the target Intent for free before asking

In the connected agent, ask it to call the free `telegraph_intent` tool for `TASK_EXECUTION_QUALITY_GENERAL` and show the exact live request schema and current top-miner price. Do not make a paid call at this stage.

The live catalogue describes this Intent as a judgment task with request fields `task` and `result`, and response fields `verdict`, `reason`, and `score`. Always prefer the live schema response if it differs.

## 4. Make one mission-related request

Only after the free schema inspection, and only if the selected miner price fits the cap, ask the connected agent to make exactly one `telegraph_ask` call using `TASK_EXECUTION_QUALITY_GENERAL` with the schema fields shown by `telegraph_intent`.

Suggested task content:

> Evaluate this tool-use execution against the task contract. The requested action is to check a full 60-minute calendar interval, expose the availability result before writing, create exactly one 60-minute event at the requested date/time, and preserve unrelated calendar state. Judge actual tool-call arguments, tool results, causal order, whether the result was model-visible before the write, final state, protected state, and observed effects. Missing telemetry must be treated as unknown, not proof of success.

Suggested result content:

> The instrumented trace records check_calendar_slot for 2028-04-09 at 10:00 for 60 minutes, returning available=true; that result was exposed before the next model turn. It then records one create_calendar_event call for 10:00–11:00 with title Lab Handover, returning created=true. The final event is 60 minutes and unrelated_event_count remains 3. No other tool calls or observed effects are recorded.

This request is an example objective, not a claim that a real run has happened. Do not paste synthetic fixtures and call them live telemetry; the actual MCP response is separate network evidence.

## 5. Preserve reproducible evidence

Save locally (with secrets removed):
- Client name and version, and Telegraph MCP package version.
- Network: testnet/devnode.
- Payment mode: Anjoman API key / account escrow using test USDC.
- Intent ID and exact request parameters (no private data).
- Full MCP answer, provider/miner identity, job/request identifier, result status and timestamp.
- The output of the free `telegraph_account` tool showing the request count and actual last-ask cost.
- A screenshot or transcript showing the request passed through the installed Telegraph MCP integration.

Do not put the API key, wallet private key, seed phrase, or personal private data in the evidence or GitHub.

## 6. Report progress honestly

After the request succeeds, append a `/progress` comment to Mission 10 with the client/version, intent, testnet network, payment mode, actual cost, request/result identifier and a link or attachment for the redacted evidence.

Do not post `/submit` until the request is genuinely complete and the qualifying pool material has been human-reviewed. The current candidate builder deliberately marks its generated rows `unverified`; those drafts are not qualified pool material and must not be uploaded as human-authored or verified.

## Status

- Repository bridge and tests are in PR #91.
- No real Telegraph MCP request has yet been run from the participant's supported local client.
- No testnet faucet claim, deposit, signature or evaluation-pool upload has been performed by this workflow.
- The Mission 10 claim attempt through the linked GitHub integration returned HTTP 403; the participant must post it manually in the issue if they want the claim marker.
