import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { mkdir, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";

const INTENTS = [
  {
    name: "TASK_EXECUTION_QUALITY_GENERAL",
    params: ["task", "result"],
    answers: ["verdict", "reason", "score"],
  },
  {
    name: "LLM_OUTPUT_EVALUATION_GENERAL",
    params: ["task", "output"],
    answers: ["rating", "score", "strengths", "errors"],
  },
];
const telegraphHome = join(tmpdir(), "ghostcap-telegraph-mcp-home-" + process.pid);
await mkdir(telegraphHome, { recursive: true });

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
  if (result && result.isError) {
    const message = (result.content || [])
      .filter((part) => part.type === "text")
      .map((part) => part.text)
      .join("\n");
    throw new Error(toolName + " failed: " + (message || "unknown MCP error"));
  }
  const content = (result && result.content || [])
    .filter((part) => part.type === "text")
    .map((part) => part.text)
    .join("\n");
  if (!content) throw new Error(toolName + " returned no text content");
  try { return JSON.parse(content); }
  catch { throw new Error(toolName + " returned non-JSON content: " + content.slice(0, 800)); }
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
  const askTool = (availableTools.tools || []).find((tool) => tool.name === "telegraph_ask");
  if (!askTool) throw new Error("Official Telegraph MCP server did not expose telegraph_ask");
  const askProperties = (askTool.inputSchema && askTool.inputSchema.properties) || {};
  for (const field of ["intent", "params"]) {
    if (!Object.hasOwn(askProperties, field)) {
      throw new Error("telegraph_ask is missing the expected " + field + " input");
    }
  }

  const reports = [];
  for (const definition of INTENTS) {
    const intent = parseToolResult(
      await client.callTool({ name: "telegraph_intent", arguments: { intent: definition.name } }),
      "telegraph_intent",
    );
    const miners = parseToolResult(
      await client.callTool({ name: "telegraph_find_miners", arguments: { intent: definition.name, limit: 20 } }),
      "telegraph_find_miners",
    );
    const requiredParams = new Set((intent.params || []).filter((item) => item.required).map((item) => item.name));
    const answerFields = new Set((intent.answer_fields || []).map((item) => item.name));
    for (const field of definition.params) {
      if (!requiredParams.has(field)) throw new Error(definition.name + ": missing required parameter " + field);
    }
    for (const field of definition.answers) {
      if (!answerFields.has(field)) throw new Error(definition.name + ": missing response field " + field);
    }
    if (!Array.isArray(miners.miners) || miners.miners.length === 0) {
      throw new Error(definition.name + ": telegraph_find_miners returned no providers");
    }
    reports.push({
      intent: intent.intent,
      kind: intent.kind,
      params: intent.params,
      answer_fields: intent.answer_fields,
      miner_count: miners.count,
      miners: miners.miners.map((miner) => ({
        id: miner.id,
        slug: miner.slug,
        name: miner.name,
        status: miner.status,
        price_usd: miner.price_usd,
        rank: miner.rank,
        endpoints: miner.endpoints,
      })),
    });
  }

  const proof = {
    proof_type: "official_telegraph_mcp_read_only_preflight",
    transport: "stdio",
    server_package: "@telegraphprotocol/telegraph-protocol-mcp@2.4.4",
    api_key_configured: false,
    wallet_configured: false,
    paid_tools_called: false,
    ask_tool_schema: { name: askTool.name, properties: Object.keys(askProperties) },
    calls: reports,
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
