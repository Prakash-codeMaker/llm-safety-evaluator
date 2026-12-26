import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

const require = createRequire(import.meta.url);
const MAX_SPEND_USD = 0.01;
const INTENT = "TASK_EXECUTION_QUALITY_GENERAL";
const OUT_DIR = "artifacts/telegraph-api-key-one-shot";
const OUT_FILE = `${OUT_DIR}/evidence.json`;
const SERVER_PACKAGE = "@telegraphprotocol/telegraph-protocol-mcp";

const evidence = {
  protocol: "Official Telegraph Protocol MCP over stdio",
  mcp_server_package: SERVER_PACKAGE,
  intent: INTENT,
  payment_mode: "Anjoman API key / account escrow",
  network: "Telegraph Ethereum Sepolia testnet node",
  maxSpendUsd: MAX_SPEND_USD,
  secret_value_recorded: false,
  paid_tool_calls: 0,
  retries: 0,
  startedAt: new Date().toISOString(),
  status: "not_started"
};

async function save(status, extra = {}) {
  evidence.status = status;
  Object.assign(evidence, extra);
  await mkdir(OUT_DIR, { recursive: true });
  await writeFile(OUT_FILE, JSON.stringify(evidence, null, 2) + "\n");
  const summary = [
    "## Telegraph MCP one-shot result",
    "",
    `- Status: **${evidence.status}**`,
    `- Transport: official MCP stdio client`,
    `- Intent: ${evidence.intent}`,
    `- Maximum spend: $${evidence.maxSpendUsd.toFixed(2)}`,
    `- Actual cost: ${evidence.costUsd ?? "not reported"}`,
    `- Paid MCP tool calls: ${evidence.paid_tool_calls}`,
    `- Retries: ${evidence.retries}`,
    `- API key value recorded: no`,
    "",
    "The full redacted evidence is in the workflow artifact."
  ].join("\n");
  if (process.env.GITHUB_STEP_SUMMARY) {
    await writeFile(process.env.GITHUB_STEP_SUMMARY, summary + "\n", { flag: "a" });
  }
}

const key = process.env.TELEGRAPH_API_KEY;
if (!key) {
  await save("blocked_missing_secret", {
    message: "TELEGRAPH_API_KEY is not configured as a GitHub Actions secret. No MCP server was started and no network request was made."
  });
  console.error("Missing TELEGRAPH_API_KEY; no request was made.");
  process.exit(2);
}

function readText(result) {
  return (result?.content || [])
    .filter((part) => part.type === "text")
    .map((part) => part.text)
    .join("\n");
}

function readJsonToolResult(result, label) {
  const raw = readText(result);
  if (result?.isError) throw new Error(`${label} returned an MCP tool error: ${raw.slice(0, 2000)}`);
  try {
    return JSON.parse(raw);
  } catch {
    throw new Error(`${label} did not return JSON; refusing to guess. Response: ${raw.slice(0, 2000)}`);
  }
}

let client;
try {
  const serverEntry = require.resolve(SERVER_PACKAGE);
  const childEnv = Object.fromEntries(Object.entries({
    PATH: process.env.PATH || "",
    HOME: process.env.HOME || "/tmp",
    TELEGRAPH_HOME: process.env.TELEGRAPH_HOME,
    TELEGRAPH_URL: process.env.TELEGRAPH_URL || "https://devnode.telegraphprotocol.com",
    TELEGRAPH_API_URL: process.env.TELEGRAPH_API_URL || "https://backend.telegraphprotocol.com",
    TELEGRAPH_API_KEY: key,
    TELEGRAPH_KEY_PAYMENT: "escrow",
    TELEGRAPH_MAX_ASK_USD: "0.01",
    TELEGRAPH_DAILY_LIMIT_USD: "0.01",
    TELEGRAPH_MAX_BUDGET_USDC: "10000"
  }).filter(([, value]) => value !== undefined));

  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [serverEntry],
    env: childEnv,
    stderr: "inherit"
  });
  client = new Client({ name: "ghostcap-telegraph-mission10", version: "1.0.0" });
  await client.connect(transport);

  const listed = await client.listTools();
  const byName = new Map(listed.tools.map((tool) => [tool.name, tool]));
  for (const name of ["telegraph_account", "telegraph_ask"]) {
    if (!byName.has(name)) throw new Error(`Official Telegraph MCP server did not expose required tool: ${name}`);
  }
  evidence.server_version = byName.get("telegraph_ask")?.annotations?.title || "official package";
  evidence.mcp_transport = "stdio";
  evidence.free_tools_verified = true;

  // Read-only balance precheck through the official MCP tool.
  const account = readJsonToolResult(
    await client.callTool({ name: "telegraph_account", arguments: {} }),
    "telegraph_account"
  );
  const available = Number(account?.balance?.spendable_usd);
  evidence.availableBalanceUsd = Number.isFinite(available) ? available : null;
  evidence.balanceCheckedAt = new Date().toISOString();

  if (!Number.isFinite(available)) {
    await save("blocked_balance_unreadable", {
      message: "telegraph_account did not expose a numeric balance.spendable_usd. No paid MCP request was sent.",
      accountSummary: account
    });
    console.error("Could not verify available balance; no paid request was sent.");
    process.exitCode = 3;
  } else if (available < MAX_SPEND_USD) {
    await save("blocked_insufficient_balance", {
      message: "Available account balance is below $0.01. No paid MCP request was sent."
    });
    console.error("Insufficient available balance; no paid request was sent.");
    process.exitCode = 4;
  } else {
    const task = "Evaluate this explicitly scripted GHOSTCAP tool-use example against its execution contract. Check exact tool arguments, the full 60-minute interval, causal order, whether the availability result was model-visible before the write, final state, and preservation of unrelated state. Treat missing telemetry as unknown rather than proof of success. This is a deterministic synthetic fixture, not a live production trace.";
    const resultText = "Scripted fixture: check_calendar_slot was called for 2028-04-09 at 10:00 for 60 minutes and returned available=true. That result was exposed before the next model turn. One create_calendar_event call then requested 10:00–11:00 with title Lab Handover and returned created=true. Final state records one 60-minute event and unrelated_event_count=3. No other tool calls or observed effects are included in this fixture.";

    evidence.status = "sending_one_mcp_request";
    await save("sending_one_mcp_request");

    // Exactly one paid call through the official Telegraph MCP server.
    evidence.paid_tool_calls = 1;
    let ask;
    try {
      ask = await client.callTool({
        name: "telegraph_ask",
        arguments: {
          intent: INTENT,
          params: { task, result: resultText },
          max_budget_usd: MAX_SPEND_USD
        }
      });
    } catch (error) {
      await save("request_outcome_unknown_do_not_retry", {
        message: "The one telegraph_ask call ended without a readable MCP result. Check Anjoman account/spend before any further action.",
        error: String(error?.message || error)
      });
      console.error("MCP ask outcome unknown; do not retry.");
      process.exitCode = 5;
    }

    if (ask) {
      const raw = readText(ask);
      let parsed;
      try { parsed = JSON.parse(raw); }
      catch { parsed = { text: raw.slice(0, 12000) }; }

      evidence.mcp_is_error = Boolean(ask.isError);
      evidence.answer = parsed?.answer ?? null;
      evidence.miner = parsed?.miner ?? null;
      evidence.fulfillment = parsed?.fulfillment ?? null;
      evidence.costUsd = Number.isFinite(Number(parsed?.cost_usd)) ? Number(parsed.cost_usd) : null;
      evidence.receipt = parsed?.receipt ?? null;
      evidence.signal_hash = parsed?.signal_hash ?? null;
      evidence.resultSummary = parsed;
      evidence.finishedAt = new Date().toISOString();

      // Read-only account snapshot after the ask; never issue a second paid request.
      try {
        const after = readJsonToolResult(
          await client.callTool({ name: "telegraph_account", arguments: {} }),
          "telegraph_account after ask"
        );
        evidence.balanceAfterUsd = Number.isFinite(Number(after?.balance?.spendable_usd))
          ? Number(after.balance.spendable_usd) : null;
        evidence.accountTotalsAfter = after?.totals ?? null;
      } catch (error) {
        evidence.postAskAccountCheckError = String(error?.message || error);
      }

      if (ask.isError) {
        await save("mcp_request_rejected_no_retry", {
          message: "The official MCP server returned an error. No retry was attempted."
        });
        console.error("MCP request returned an error; no retry.");
        process.exitCode = 6;
      } else {
        await save(evidence.answer ? "completed" : "accepted_without_answer_check_account", {
          message: evidence.answer
            ? "One official telegraph_ask returned an answer. The request used an explicitly labelled synthetic fixture."
            : "One official telegraph_ask returned without a parsed answer. Inspect the account job/ask history; do not resubmit blindly."
        });
        console.log(`Telegraph MCP one-shot status: ${evidence.status}; cost: ${evidence.costUsd ?? "not reported"}`);
      }
    }
  }
} catch (error) {
  await save("failed_without_retry", {
    message: "Unexpected error. Inspect the account ask history before any further action.",
    error: String(error?.stack || error)
  });
  console.error("Telegraph MCP runner failed; no retry was attempted.");
  process.exitCode ||= 7;
} finally {
  if (client) await client.close().catch(() => {});
}
