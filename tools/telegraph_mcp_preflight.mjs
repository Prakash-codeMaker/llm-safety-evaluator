import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { mkdir, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

const INTENT = "TASK_EXECUTION_QUALITY_GENERAL";
const telegraphHome = join(tmpdir(), `ghostcap-telegraph-mcp-home-${process.pid}`);
await mkdir(telegraphHome, { recursive: true });

// Pass a small allow-list rather than inheriting the CI environment. This
// prevents unrelated CI secrets, Anjoman keys, and wallet variables from
// reaching the child process at all.
const serverEnv = {
  PATH: process.env.PATH || "",
  HOME: telegraphHome,
  TMPDIR: process.env.RUNNER_TEMP || tmpdir(),
  TELEGRAPH_ALLOW_AGENT_DEPOSIT: "false",
  TELEGRAPH_HOME: telegraphHome,
  TELEGRAPH_URL: "https://devnode.telegraphprotocol.com",
  NO_COLOR: "1",
};

function parseToolResult(result, toolName) {
  if (result?.isError) {
    const message = (result.content || [])
      .filter((part) => part.type === "text")
      .map((part) => part.text)
      .join("\n");
    throw new Error(`${toolName} failed: ${message || "unknown MCP error"}`);
  }
  const content = (result?.content || [])
    .filter((part) => part.type === "text")
    .map((part) => part.text)
    .join("\n");
  if (!content) throw new Error(`${toolName} returned no text content`);
  try {
    return JSON.parse(content);
  } catch {
    throw new Error(`${toolName} returned non-JSON content: ${content.slice(0, 800)}`);
  }
}

const transport = new StdioClientTransport({
  command: "npx",
  args: ["--yes", "@telegraphprotocol/telegraph-protocol-mcp@2.4.4"],
  env: serverEnv,
});
const client = new Client(
  { name: "ghostcap-mission10-mcp-preflight", version: "1.0.0" },
  { capabilities: {} },
);

try {
  await client.connect(transport);

  const availableTools = await client.listTools();
  const askTool = (availableTools.tools || []).find(tool => tool.name === "telegraph_ask");
  if (!askTool) throw new Error("Official Telegraph MCP server did not expose telegraph_ask");
  const askProperties = askTool.inputSchema?.properties || {};
  for (const field of ["intent", "params"]) {
    if (!Object.hasOwn(askProperties, field)) {
      throw new Error(`telegraph_ask is missing the expected ${field} input for canonical Mission 10 requests`);
    }
  }

  // Both calls are official, read-only Telegraph MCP tools. No telegraph_ask,
  // telegraph_ask_miner, wallet, API key, deposit, or payment route is invoked.
  const intent = parseToolResult(
    await client.callTool({
      name: "telegraph_intent",
      arguments: { intent: INTENT },
    }),
    "telegraph_intent",
  );
  const miners = parseToolResult(
    await client.callTool({
      name: "telegraph_find_miners",
      arguments: { intent: INTENT, limit: 20 },
    }),
    "telegraph_find_miners",
  );

  const requiredParams = new Set(
    (intent.params || []).filter((item) => item.required).map((item) => item.name),
  );
  const answerFields = new Set((intent.answer_fields || []).map((item) => item.name));
  for (const field of ["task", "result"]) {
    if (!requiredParams.has(field)) {
      throw new Error(`Canonical Intent is missing required request parameter: ${field}`);
    }
  }
  for (const field of ["verdict", "reason", "score"]) {
    if (!answerFields.has(field)) {
      throw new Error(`Canonical Intent is missing expected response field: ${field}`);
    }
  }
  if (!Array.isArray(miners.miners) || miners.miners.length === 0) {
    throw new Error("telegraph_find_miners returned no providers for the target Intent");
  }

  const proof = {
    proof_type: "official_telegraph_mcp_read_only_preflight",
    transport: "stdio",
    server_package: "@telegraphprotocol/telegraph-protocol-mcp@2.4.4",
    api_key_configured: false,
    wallet_configured: false,
    paid_tools_called: false,
    ask_tool_schema: {
      name: askTool.name,
      properties: Object.keys(askProperties),
    },
    calls: [
      {
        tool: "telegraph_intent",
        intent: intent.intent,
        kind: intent.kind,
        params: intent.params,
        answer_fields: intent.answer_fields,
      },
      {
        tool: "telegraph_find_miners",
        intent: miners.intent,
        count: miners.count,
        miners: miners.miners.map((miner) => ({
          id: miner.id,
          slug: miner.slug,
          name: miner.name,
          status: miner.status,
          price_usd: miner.price_usd,
          rank: miner.rank,
          endpoints: miner.endpoints,
        })),
      },
    ],
    note: "This proves free MCP discovery and schema access only. It is not a paid telegraph_ask or a routed request to the unregistered GHOSTCAP miner.",
  };
  const proofText = JSON.stringify(proof, null, 2);
  console.log(proofText);
  const outputPath = process.env.GHOSTCAP_MCP_PREFLIGHT_OUTPUT;
  if (outputPath) {
    await mkdir(dirname(outputPath), { recursive: true });
    await writeFile(outputPath, proofText + "\n", "utf8");
  }
} finally {
  await client.close();
}
