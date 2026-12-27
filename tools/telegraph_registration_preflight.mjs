import { createHash } from "node:crypto";
import { readFile, writeFile, mkdir } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { createPublicClient, http, parseAbi } from "viem";
import { sepolia } from "viem/chains";
import YAML from "yaml";

const SLUG = "ghostcap-verified-execution";
const NODE = "https://devnode.telegraphprotocol.com";
const RPC = "https://ethereum-sepolia-rpc.publicnode.com";
const DIAMOND = "0x72a70e949362670Bf8bceAd24eFC5b8f950aa08b";
const EXPECTED_USDC = "0xcc194e1a843B658526D0D5C431f670028582Ae17";
const ZERO = "0x0000000000000000000000000000000000000000";
const YAML_PATH = resolve(process.env.GHOSTCAP_MINER_YAML || "telegraph/mission10/ghostcap-verified-execution-miner.yaml");
const YAML_REF = "271246927bc0889c8524b8821b9f61969635c99d";
const YAML_URL = "https://raw.githubusercontent.com/Prakash-codeMaker/llm-safety-evaluator/" + YAML_REF + "/telegraph/mission10/ghostcap-verified-execution-miner.yaml";
const VALIDATION_URL = "https://anjoman.ai/dashboard/validate";

const INTENTS = {
  TASK_EXECUTION_QUALITY_GENERAL: {
    endpoint: "/evaluate",
    request: ["task", "result"],
    response: ["verdict", "reason", "score"],
    mappedResponse: ["verdict"],
  },
  LLM_OUTPUT_EVALUATION_GENERAL: {
    endpoint: "/evaluate-output",
    request: ["task", "output"],
    response: ["rating", "score", "strengths", "errors"],
    mappedResponse: ["rating"],
  },
};

const TOP_LEVEL = new Set([
  "version", "kind", "id", "protocol", "slug", "name", "description", "base_url",
  "input_schema", "output_schema", "intent_mapping", "polling", "cache_ttl_sec",
  "rate_limit_per_sec", "circuit_threshold", "circuit_cooldown_seconds", "docs",
  "limitations", "auth", "endpoints", "semantics",
]);
const ENDPOINT_FIELDS = new Set([
  "path", "external_path", "method", "description", "intents", "params",
  "endpoint_base_url", "content_type", "multipart_fields", "param_map",
]);
const PARAM_FIELDS = new Set(["name", "type", "intents", "description", "accepted_fields"]);
const MAPPING_SIGNAL_FIELDS = new Set(["confidence_field", "label_field", "reason_field"]);

function assert(condition, message) {
  if (!condition) throw new Error(message);
}
function unknownKeys(value, allowed, path) {
  for (const key of Object.keys(value || {})) {
    assert(allowed.has(key), path + ": additional property " + JSON.stringify(key) + " is not allowed");
  }
}
function sameSet(actual, expected) {
  return actual.size === expected.size && Array.from(expected).every((value) => actual.has(value));
}

const yamlBytes = await readFile(YAML_PATH);
const yamlText = yamlBytes.toString("utf8");
const yamlHash = "0x" + createHash("sha256").update(yamlBytes).digest("hex");
const hostedYamlResponse = await fetch(YAML_URL);
assert(hostedYamlResponse.ok, "immutable hosted YAML returned HTTP " + hostedYamlResponse.status);
const hostedYamlBytes = Buffer.from(await hostedYamlResponse.arrayBuffer());
const hostedYamlHash = "0x" + createHash("sha256").update(hostedYamlBytes).digest("hex");
assert(hostedYamlHash === yamlHash, "hosted YAML SHA-256 mismatch: " + hostedYamlHash);
const doc = YAML.parse(yamlText);

const validationResponse = await fetch(VALIDATION_URL, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ yaml: yamlText }),
});
const validationContentType = validationResponse.headers.get("content-type") || "";
const validationText = await validationResponse.text();
let validation = null;
let validationStatus = "unavailable";
let validationDiagnostic = null;
if (validationContentType.toLowerCase().includes("application/json")) {
  try { validation = JSON.parse(validationText); }
  catch { throw new Error("Telegraph validation API returned invalid JSON: " + validationText.slice(0, 1000)); }
  assert(validationResponse.ok, "Telegraph validation API returned HTTP " + validationResponse.status + ": " + JSON.stringify(validation));
  assert(validation.valid === true, "Telegraph rejected the miner YAML: " + JSON.stringify(validation.errors || validation));
  assert(Array.isArray(validation.results) && validation.results.length === Object.keys(INTENTS).length,
    "Telegraph validation did not return one endpoint result per supported Intent");
  for (const result of validation.results) {
    assert(result.success === true && result.status !== 401 && result.status !== 403 && result.status < 500,
      "Telegraph endpoint sandbox test failed: " + JSON.stringify(result));
  }
  validationStatus = "passed";
} else {
  validationDiagnostic = "Documented validation URL currently returns HTTP " + validationResponse.status
    + " with " + (validationContentType || "unknown content type") + "; final URL: " + validationResponse.url;
}

unknownKeys(doc, TOP_LEVEL, "(root)");
for (const key of ["version", "kind", "slug", "name", "base_url", "endpoints", "semantics"]) {
  assert(doc[key] !== undefined, "(root): " + key + " is required for a routable miner");
}
assert(doc.version === "1", "version must be string '1'");
assert(doc.kind === "miner", "kind must be 'miner'");
assert(doc.slug === SLUG, "slug mismatch: expected " + SLUG);
assert(/^https?:\/\//.test(doc.base_url), "base_url must be http(s)");
assert(Array.isArray(doc.endpoints) && doc.endpoints.length === Object.keys(INTENTS).length,
  "one endpoint is required for each supported Mission 10 Intent");

assert(doc.input_schema && doc.input_schema.type === "object", "input_schema must describe an object request body");
for (const field of ["task", "result", "output"]) {
  assert(doc.input_schema.properties && doc.input_schema.properties[field]
    && doc.input_schema.properties[field].type === "string", "input_schema." + field + " must be a string");
  assert(doc.input_schema.properties[field].maxLength === 4500, "input_schema." + field + ".maxLength must be 4500");
}
assert((doc.input_schema.required || []).includes("task"), "input_schema must require the shared task field");

assert(doc.output_schema && doc.output_schema.type === "object", "output_schema must describe an object response");
for (const field of ["verdict", "reason", "score", "rating", "strengths", "errors"]) {
  assert(doc.output_schema.properties && doc.output_schema.properties[field], "output_schema." + field + " is missing");
}
assert(doc.output_schema.properties.verdict.enum.join("|") === "satisfies|partially_satisfies|fails",
  "output_schema.verdict must expose the three canonical task-quality verdicts");
assert(doc.output_schema.properties.score.type === "number"
  && doc.output_schema.properties.score.minimum === 0
  && doc.output_schema.properties.score.maximum === 10,
  "output_schema.score must be a number in the 0–10 range");
assert(doc.output_schema.properties.rating.enum.join("|") === "Excellent|Good|Acceptable|Poor|Fails",
  "output_schema.rating must expose the canonical LLM-output rating enum");
for (const field of ["strengths", "errors"]) {
  assert(doc.output_schema.properties[field].type === "array"
    && doc.output_schema.properties[field].items.type === "string",
    "output_schema." + field + " must be an array of strings");
}

const expectedSupported = new Set(Object.keys(INTENTS));
const supported = new Set(doc.semantics.supported_intents || []);
assert(sameSet(supported, expectedSupported), "semantics.supported_intents must contain exactly the two checked canonical Intents");
const endpointIntents = new Set(doc.endpoints.flatMap((endpoint) => endpoint.intents || []));
assert(sameSet(endpointIntents, expectedSupported), "endpoint Intent list must match semantics.supported_intents");
unknownKeys(doc.semantics.signal_mapping || {}, MAPPING_SIGNAL_FIELDS, "semantics.signal_mapping");

const liveIntentReports = [];
for (const [intent, definition] of Object.entries(INTENTS)) {
  const endpoint = doc.endpoints.find((item) => item.path === definition.endpoint);
  assert(endpoint, intent + ": missing endpoint " + definition.endpoint);
  unknownKeys(endpoint, ENDPOINT_FIELDS, "endpoint " + definition.endpoint);
  assert(endpoint.method === "POST", intent + ": endpoint must use POST");
  assert(Array.isArray(endpoint.intents) && endpoint.intents.length === 1 && endpoint.intents[0] === intent,
    intent + ": endpoint must be mapped only to that canonical Intent");
  const requiredParams = endpoint.params && endpoint.params.body && endpoint.params.body.required || [];
  for (const name of definition.request) {
    const param = requiredParams.find((candidate) => candidate.name === name);
    assert(param, intent + ": YAML must require body parameter " + name);
    unknownKeys(param, PARAM_FIELDS, intent + " parameter " + name);
    assert(param.type === "string", intent + ": " + name + " must be a string");
    assert(Array.isArray(param.intents) && param.intents.includes(intent),
      intent + ": parameter " + name + " must map to the exact canonical Intent");
    assert(typeof param.description === "string" && param.description.includes("4,500 characters"),
      intent + ": parameter " + name + " must document the 4,500-character cap");
  }

  const liveResponse = await fetch(NODE + "/engine/v1/intents/" + encodeURIComponent(intent));
  assert(liveResponse.ok, intent + ": canonical Intent lookup failed with HTTP " + liveResponse.status);
  const liveDoc = await liveResponse.json();
  assert(liveDoc.lifecycle && liveDoc.lifecycle.state === "active", intent + ": canonical Intent is not active");
  const liveParams = new Set((liveDoc.request && liveDoc.request.params || []).filter((param) => param.required).map((param) => param.name));
  const liveFields = new Map((liveDoc.response && liveDoc.response.fields || []).map((field) => [field.name, field]));
  for (const name of definition.request) assert(liveParams.has(name), intent + ": live node is missing required request param " + name);
  for (const name of definition.response) assert(liveFields.has(name), intent + ": live node is missing response field " + name);

  const mapping = doc.intent_mapping && doc.intent_mapping[intent];
  assert(mapping && mapping.endpoint === endpoint.path, intent + ": intent_mapping endpoint does not match");
  for (const name of definition.request) assert(mapping.input && mapping.input[name] && mapping.input[name].from === name, intent + ": input mapping is incorrect for " + name);
  for (const name of definition.mappedResponse || definition.response) {
    assert(mapping.output && mapping.output[name] && mapping.output[name].path === name, intent + ": output mapping is incorrect for " + name);
  }
  if (intent === "TASK_EXECUTION_QUALITY_GENERAL") {
    assert(liveFields.get("verdict").type === "enum", "task-quality verdict must be an enum");
    assert((liveFields.get("verdict").allowed || []).join("|") === "satisfies|partially_satisfies|fails",
      "task-quality verdict enum does not match the canonical node schema");
    assert(liveFields.get("reason").type === "string" && liveFields.get("reason").off_chain === true,
      "task-quality reason must remain off-chain");
    assert(liveFields.get("score").type === "number" && liveFields.get("score").off_chain === true,
      "task-quality score must remain off-chain");
  }
  if (intent === "LLM_OUTPUT_EVALUATION_GENERAL") {
    assert(liveFields.get("rating").type === "enum", "LLM output rating must be an enum");
    assert((liveFields.get("rating").allowed || []).join("|") === "Excellent|Good|Acceptable|Poor|Fails",
      "LLM output rating enum does not match the canonical node schema");
    assert(liveFields.get("score").type === "number", "LLM output score must be numeric");
    assert(liveFields.get("score").off_chain === true, "LLM output score must remain off-chain");
    assert(liveFields.get("strengths").type === "list" && liveFields.get("strengths").off_chain === true,
      "LLM output strengths must be an off-chain list");
    assert(liveFields.get("errors").type === "list" && liveFields.get("errors").off_chain === true,
      "LLM output errors must be an off-chain list");
  }

  liveIntentReports.push({
    intent,
    class: liveDoc.class,
    lifecycle: liveDoc.lifecycle,
    request_params: liveDoc.request.params,
    response_fields: liveDoc.response.fields,
    onchain_ready: liveDoc.onchain && liveDoc.onchain.ready !== undefined ? liveDoc.onchain.ready : null,
  });
}

const slugUrl = NODE + "/engine/validator/v1/miners/" + SLUG;
const slugResponse = await fetch(slugUrl);
const slugBodyText = await slugResponse.text();
let slugBody;
try { slugBody = JSON.parse(slugBodyText); } catch { slugBody = slugBodyText.slice(0, 1200); }
const slugAvailable = slugResponse.status === 404
  && (typeof slugBody === "object" ? /miner not found/i.test(slugBody.error || "") : false);
assert(slugAvailable, "slug availability could not be confirmed safely (HTTP " + slugResponse.status + ")");

const minerListResponse = await fetch(NODE + "/api/miners");
assert(minerListResponse.ok, "miner catalogue lookup failed: HTTP " + minerListResponse.status);
const minerList = await minerListResponse.json();
assert(Array.isArray(minerList), "unexpected /api/miners payload");
const currentSlugMatch = minerList.find((miner) => miner.slug === SLUG);
assert(!currentSlugMatch, "slug already appears in current active miner catalogue");

const chain = createPublicClient({ chain: sepolia, transport: http(RPC, { timeout: 20000 }) });
const abi = parseAbi([
  "function usdcToken() view returns (address)",
  "function machinaToken() view returns (address)",
  "function minerBondParams() view returns (uint256,uint256,uint256,uint256,uint256)",
  "function quoteMinerBond(uint256 n) view returns (uint256,uint256)",
  "function isCanonicalIntent(string intent) view returns (bool)",
]);
const intentNames = Object.keys(INTENTS);
const [chainId, usdc, machina, bondParams, bondQuote, ...canonicalFlags] = await Promise.all([
  chain.getChainId(),
  chain.readContract({ address: DIAMOND, abi, functionName: "usdcToken" }),
  chain.readContract({ address: DIAMOND, abi, functionName: "machinaToken" }),
  chain.readContract({ address: DIAMOND, abi, functionName: "minerBondParams" }),
  chain.readContract({ address: DIAMOND, abi, functionName: "quoteMinerBond", args: [BigInt(intentNames.length)] }),
  ...intentNames.map((intent) => chain.readContract({
    address: DIAMOND, abi, functionName: "isCanonicalIntent", args: [intent],
  })),
]);
assert(chainId === 11155111, "wrong chain id: " + chainId);
assert(usdc.toLowerCase() === EXPECTED_USDC.toLowerCase(), "USDC contract mismatch: " + usdc);
assert(machina.toLowerCase() === ZERO.toLowerCase(), "unexpected MACHINA token configured: " + machina);
assert(canonicalFlags.every(Boolean), "one or more supported Intents are not canonical according to the Sepolia Diamond");
const quotedUsd = BigInt(bondQuote[0]);
const quotedUsdc = BigInt(bondQuote[1]);
assert(quotedUsd > 0n && quotedUsd === quotedUsdc, "two-Intent bond quote is unexpected");

const report = {
  checked_at: new Date().toISOString(),
  yaml: {
    path: YAML_PATH,
    sha256: yamlHash,
    immutable_hosted_url: YAML_URL,
    hosted_sha256: hostedYamlHash,
    hosted_bytes_match: hostedYamlHash === yamlHash,
    slug: doc.slug,
    schema_static_checks: "passed against official two-Intent request/response fields",
    endpoints: doc.endpoints.map(({ path, method, intents }) => ({ path, method, intents })),
    supported_intents: doc.semantics.supported_intents,
    input_max_length_each: 4500,
    rate_limit_per_sec: doc.rate_limit_per_sec,
    daily_account_quota: (doc.limitations || []).find((item) => item.code === "ACCOUNT_QUOTA"),
  },
  live_node: {
    intents: liveIntentReports,
    slug_lookup: { status: slugResponse.status, available: slugAvailable, response: slugBody },
    active_miner_catalogue_count: minerList.length,
    slug_present_in_catalogue: Boolean(currentSlugMatch),
  },
  sepolia: {
    chain_id: chainId,
    diamond: DIAMOND,
    usdc_token: usdc,
    machina_token: machina,
    machina_configured: machina.toLowerCase() !== ZERO.toLowerCase(),
    miner_bond_params_raw: bondParams.map(String),
    two_intent_bond_usdc_base_units: quotedUsdc.toString(),
    two_intent_bond_usdc: Number(quotedUsdc) / 1e6,
    one_intent_min_price_usdc_base_units: "10000",
    canonical_intents_on_chain: intentNames.map((intent, index) => ({ intent, canonical: canonicalFlags[index] })),
    transaction_sent: false,
    wallet_required_for_this_preflight: false,
  },
  validation_endpoint: {
    url: VALIDATION_URL,
    status: validationStatus,
    http_status: validationResponse.status,
    content_type: validationContentType,
    final_url: validationResponse.url,
    valid: validation ? validation.valid : null,
    slug: validation ? validation.slug : null,
    endpoint_results: (validation && validation.results || []).map(({ path, method, status, success, latency_ms }) => ({ path, method, status, success, latency_ms })),
    diagnostic: validationDiagnostic,
    wallet_required_for_public_api: false,
    note: validationStatus === "passed"
      ? "Official public Telegraph API validation and live endpoint sandbox test completed."
      : "Public URL did not return JSON; authenticated Earn UI sandbox validation remains necessary.",
  },
  remaining: [
    ...(validationStatus === "passed" ? [] : ["Complete authenticated Earn UI endpoint sandbox validation; the public API URL redirected to the Earn dashboard"]),
    "Review the final fee address and registering wallet",
    "Approve the exact quoted two-Intent test-USDC bond only after owner approval",
    "Pay Sepolia gas and register on-chain",
    "Wait for node-side per-Intent validation and activation",
    "Run real mission-related paid Telegraph MCP requests after activation",
    "Record the 2–5 minute demo and submit the official entry",
  ],
};

console.log(JSON.stringify(report, null, 2));
const outputPath = process.env.GHOSTCAP_REGISTRATION_PREFLIGHT_OUTPUT;
if (outputPath) {
  await mkdir(dirname(outputPath), { recursive: true });
  await writeFile(outputPath, JSON.stringify(report, null, 2) + "\n", "utf8");
}
