import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { mkdir, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";

const INTENT = "TASK_EXECUTION_QUALITY_GENERAL";
const API_KEY = process.env.TELEGRAPH_API_KEY;
const OUTPUT = resolve(process.env.GHOSTCAP_TELEGRAPH_MCP_EVIDENCE_OUTPUT || "artifacts/telegraph_account_mcp_evidence.json");
const PAYMENT_METHOD = process.env.TELEGRAPH_KEY_PAYMENT || "escrow";
const MAX_BUDGET_USD = 0.01;

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function textContent(result) {
  return (result?.content || [])
    .filter((part) => part.type === "text")
    .map((part) => part.text)
    .join("\n");
}

const home = join(tmpdir(), `ghostcap-account-mcp-${process.pid}`);
await mkdir(home, { recursive: true });

// Only the Anjoman API key is passed to the official MCP process. No wallet,
// private key, seed phrase, browser cookie, or unrelated CI environment is inherited.
const serverEnv = {
  PATH: process.env.PATH || "",
  HOME: home,
  TMPDIR: process.env.RUNNER_TEMP || tmpdir(),
  TELEGRAPH_HOME: home,
  TELEGRAPH_URL: "https://devnode.telegraphprotocol.com",
  TELEGRAPH_API_URL: "https://backend.telegraphprotocol.com",
  TELEGRAPH_API_KEY: API_KEY || "",
  TELEGRAPH_KEY_PAYMENT: PAYMENT_METHOD,
  TELEGRAPH_DAILY_LIMIT_USD: "0.01",
  TELEGRAPH_MAX_ASK_USD: "0.01",
  TELEGRAPH_MAX_BUDGET_USDC: "10000",
  TELEGRAPH_ALLOW_AGENT_DEPOSIT: "false",
  NO_COLOR: "1",
};

assert(API_KEY && (API_KEY.startsWith("anjoman_") || API_KEY.startsWith("tgk_")),
  "Set TELEGRAPH_API_KEY to an Anjoman API key stored as a CI secret. The key is never printed or written to the evidence file.");
assert(["escrow", "solana"].includes(PAYMENT_METHOD),
  "TELEGRAPH_KEY_PAYMENT must be escrow or solana for an email/Google Anjoman account.");

const transport = new StdioClientTransport({
  command: "npx",
  args: ["--yes", "@telegraphprotocol/telegraph-protocol-mcp@2.4.4"],
  env: serverEnv,
});
const client = new Client(
  { name: "ghostcap-mission10-account-backed-evidence", version: "1.0.0" },
  { capabilities: {} },
);

try {
  await client.connect(transport);
  const listed = await client.listTools();
  const toolNames = new Set((listed.tools || []).map((tool) => tool.name));
  for (const name of ["telegraph_account", "telegraph_ask"]) {
    assert(toolNames.has(name), `Official Telegraph MCP tool not available: ${name}`);
  }

  // This read-only call verifies key mode and payment readiness without spending.
  const account = await client.callTool({ name: "telegraph_account", arguments: {} });
  assert(!account?.isError, `telegraph_account failed: ${textContent(account).slice(0, 1000)}`);
  let accountData;
  try { accountData = JSON.parse(textContent(account)); }
  catch { throw new Error("telegraph_account returned no parseable account/balance JSON; paid request was not sent."); }
  const spendable = Number(accountData?.balance?.spendable_usd);
  assert(Number.isFinite(spendable) && spendable >= MAX_BUDGET_USD,
    `Anjoman spendable balance is ${accountData?.balance?.spendable_usd ?? "unknown"} USDC; need at least $0.01 before a paid request. Claim test USDC on Anjoman and deposit it from the website. Nothing was asked.`);
  const dailyLimit = Number(accountData?.limits?.daily_limit_usd);
  const spentToday = Number(accountData?.limits?.spent_today_usd);
  assert(Number.isFinite(dailyLimit) && Number.isFinite(spentToday) &&
      spentToday + MAX_BUDGET_USD <= dailyLimit + 1e-9,
    "The MCP account's configured daily cap does not leave $0.01 available. Nothing was asked.");
  const accountMessageLimit = Number(accountData?.spend_limit_per_message_usd);
  assert(!Number.isFinite(accountMessageLimit) || accountMessageLimit >= MAX_BUDGET_USD,
    "The Anjoman account's per-message spend limit is below $0.01. Nothing was asked.");

  const askDefinition = (listed.tools || []).find((tool) => tool.name === "telegraph_ask");
  const properties = askDefinition?.inputSchema?.properties || {};
  const askArgs = {};
  const question = [
    "For the TASK_EXECUTION_QUALITY_GENERAL intent, independently assess whether the candidate result satisfies the task.",
    "Check required output fields, format, and whether the stated reason is supported by the supplied result.",
    "Return the intent's normal structured verdict and score; do not infer actions or evidence not present."
  ].join(" ");

  if (Object.hasOwn(properties, "question")) askArgs.question = question;
  else if (Object.hasOwn(properties, "query")) askArgs.query = question;

  if (Object.hasOwn(properties, "intent")) askArgs.intent = INTENT;
  if (Object.hasOwn(properties, "params")) {
    askArgs.params = {
      task: "Assess whether the candidate result follows the instruction. The result must be valid JSON with exactly the required keys verdict, reason, and score. verdict must be one of satisfies, partially_satisfies, or fails. score must be a number from 0 through 10. Check that the reason explains the verdict.",
      result: JSON.stringify({
        verdict: "satisfies",
        reason: "The response is valid JSON, contains all three required keys, uses a permitted verdict, and gives a numeric score within the required range.",
        score: 9
      })
    };
  }
  if (Object.hasOwn(properties, "max_budget_usd")) askArgs.max_budget_usd = MAX_BUDGET_USD;
  if (Object.hasOwn(properties, "maxBudgetUsd")) askArgs.maxBudgetUsd = MAX_BUDGET_USD;

  assert(Object.keys(askArgs).length > 0, "The official telegraph_ask schema did not expose the expected question/intent fields.");
  assert(askArgs.intent === INTENT && askArgs.params?.task && askArgs.params?.result,
    "The current telegraph_ask schema cannot represent the mission-related task/result request.");

  const ask = await client.callTool({ name: "telegraph_ask", arguments: askArgs });
  assert(!ask?.isError, `telegraph_ask failed: ${textContent(ask).slice(0, 2000)}`);
  const askText = textContent(ask);
  assert(askText || ask?.structuredContent, "telegraph_ask returned no receipt/result content.");

  const report = {
    proof_type: "official_telegraph_mcp_account_backed_mission10_request",
    requested_at: new Date().toISOString(),
    server_package: "@telegraphprotocol/telegraph-protocol-mcp@2.4.4",
    transport: "stdio",
    authentication: "Anjoman API key",
    wallet_private_key_configured: false,
    api_key_value_recorded: false,
    payment_method: PAYMENT_METHOD,
    max_budget_usd: MAX_BUDGET_USD,
    intent: INTENT,
    task_result_request: askArgs.params,
    account_read_only_check: "passed",
    account_balance_check: {
      spendable_usd: accountData.balance.spendable_usd,
      required_budget_usd: MAX_BUDGET_USD,
      per_message_limit_usd: accountData.spend_limit_per_message_usd,
      local_daily_limit_usd: accountData.limits.daily_limit_usd,
      local_spent_today_before_ask_usd: accountData.limits.spent_today_usd,
    },
    paid_ask_tool: "telegraph_ask",
    paid_ask_result_text: askText || null,
    paid_ask_structured_result: ask?.structuredContent || null,
    is_error: Boolean(ask?.isError),
    note: "This is a genuine account-backed MCP network request. It is not a request routed to GHOSTCAP itself unless GHOSTCAP is registered and the router selects it; it does not prove miner registration or earnings."
  };

  await mkdir(dirname(OUTPUT), { recursive: true });
  await writeFile(OUTPUT, JSON.stringify(report, null, 2) + "\n", "utf8");
  console.log(JSON.stringify({
    proof_type: report.proof_type,
    requested_at: report.requested_at,
    intent: report.intent,
    payment_method: report.payment_method,
    max_budget_usd: report.max_budget_usd,
    output: OUTPUT,
    result_saved: true
  }, null, 2));
} finally {
  await client.close();
}
