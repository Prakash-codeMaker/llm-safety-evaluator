import { createHash } from "node:crypto";
import { readFile, writeFile, mkdir } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { createPublicClient, http, parseAbi } from "viem";
import { sepolia } from "viem/chains";
import YAML from "yaml";

const INTENT = "TASK_EXECUTION_QUALITY_GENERAL";
const SLUG = "ghostcap-verified-execution";
const NODE = "https://devnode.telegraphprotocol.com";
const RPC = "https://ethereum-sepolia-rpc.publicnode.com";
const DIAMOND = "0x72a70e949362670Bf8bceAd24eFC5b8f950aa08b";
const EXPECTED_USDC = "0xcc194e1a843B658526D0D5C431f670028582Ae17";
const ZERO = "0x0000000000000000000000000000000000000000";
const YAML_PATH = resolve(process.env.GHOSTCAP_MINER_YAML || "telegraph/mission10/ghostcap-verified-execution-miner.yaml");
const YAML_URL = "https://raw.githubusercontent.com/Prakash-codeMaker/llm-safety-evaluator/70a1d59a0b353504bab4000d8e9b6d8d95bd159f/telegraph/mission10/ghostcap-verified-execution-miner.yaml";
const VALIDATION_URL = "https://integrate.telegraphprotocol.com/api/validate";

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
const PARAM_FIELDS = new Set([
  "name", "type", "intents", "description", "accepted_fields",
]);
const MAPPING_SIGNAL_FIELDS = new Set(["confidence_field", "label_field", "reason_field"]);

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function unknownKeys(value, allowed, path) {
  for (const key of Object.keys(value || {})) {
    assert(allowed.has(key), `${path}: additional property "${key}" is not allowed by current Miner YAML docs`);
  }
}

const yamlBytes = await readFile(YAML_PATH);
const yamlText = yamlBytes.toString("utf8");
const yamlHash = "0x" + createHash("sha256").update(yamlBytes).digest("hex");
const hostedYamlResponse = await fetch(YAML_URL);
assert(hostedYamlResponse.ok, `immutable hosted YAML returned HTTP ${hostedYamlResponse.status}`);
const hostedYamlBytes = Buffer.from(await hostedYamlResponse.arrayBuffer());
const hostedYamlHash = "0x" + createHash("sha256").update(hostedYamlBytes).digest("hex");
assert(hostedYamlHash === yamlHash, `hosted YAML SHA-256 mismatch: ${hostedYamlHash}`);
const doc = YAML.parse(yamlText);

// Try the documented public Telegraph validator. It may redirect to the authenticated Earn UI.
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
  catch { throw new Error(`Telegraph validation API returned invalid JSON: ${validationText.slice(0, 1000)}`); }
  assert(validationResponse.ok, `Telegraph validation API returned HTTP ${validationResponse.status}: ${JSON.stringify(validation)}`);
  assert(validation.valid === true, `Telegraph rejected the miner YAML: ${JSON.stringify(validation.errors || validation)}`);
  assert(Array.isArray(validation.results) && validation.results.length === 1,
    `Telegraph validation did not return exactly one endpoint result: ${JSON.stringify(validation.results || [])}`);
  for (const result of validation.results) {
    assert(result.success === true && result.status !== 401 && result.status !== 403 && result.status < 500,
      `Telegraph endpoint sandbox test failed: ${JSON.stringify(result)}`);
  }
  validationStatus = "passed";
} else {
  validationDiagnostic = `Expected JSON from the documented wallet-free validation API, but received ${validationContentType || "unknown content type"} at HTTP ${validationResponse.status}; final URL: ${validationResponse.url}`;
}


unknownKeys(doc, TOP_LEVEL, "(root)");
for (const key of ["version", "kind", "slug", "name", "base_url", "endpoints", "semantics"]) {
  assert(doc[key] !== undefined, `(root): ${key} is required for a routable miner`);
}
assert(doc.version === "1", "version must be string '1'");
assert(doc.kind === "miner", "kind must be 'miner'");
assert(doc.slug === SLUG, `slug mismatch: expected ${SLUG}`);
assert(/^https?:\/\//.test(doc.base_url), "base_url must be http(s)");
assert(Array.isArray(doc.endpoints) && doc.endpoints.length > 0, "at least one endpoint is required");
assert(doc.input_schema?.type === "object", "input_schema must describe an object request body");
for (const field of ["task", "result"]) {
  assert((doc.input_schema.required || []).includes(field), `input_schema must require ${field}`);
  assert(doc.input_schema.properties?.[field]?.type === "string", `input_schema.${field} must be a string`);
}
assert(doc.output_schema?.type === "object", "output_schema must describe an object response");
for (const field of ["verdict", "reason", "score"]) {
  assert((doc.output_schema.required || []).includes(field), `output_schema must require ${field}`);
  assert(doc.output_schema.properties?.[field], `output_schema.${field} is missing`);
}
assert(doc.output_schema.properties.verdict.enum?.join("|") === "satisfies|partially_satisfies|fails",
  "output_schema.verdict must expose the three canonical verdicts");
assert(doc.output_schema.properties.score.type === "number" &&
  doc.output_schema.properties.score.minimum === 0 &&
  doc.output_schema.properties.score.maximum === 10,
  "output_schema.score must be a number in the 0–10 range");
for (const field of ["task", "result"]) {
  assert(doc.input_schema.properties[field].maxLength === 4500,
    `input_schema.${field}.maxLength must respect the Telegraph MCP parameter budget`);
}
const quota = (doc.limitations || []).find(x => x.code === "ACCOUNT_QUOTA" && x.property === "rate");
assert(quota && quota.value_num === 30 && quota.window_seconds === 86400,
  "ACCOUNT_QUOTA must cap this free-tier provider at 30 requests per UTC day");
assert(doc.rate_limit_per_sec === 0.1, "rate_limit_per_sec must align with the hosted judge pacing guard");

for (const [i, endpoint] of doc.endpoints.entries()) {
  const path = `endpoints[${i}]`;
  unknownKeys(endpoint, ENDPOINT_FIELDS, path);
  for (const key of ["path", "external_path", "method", "description"]) {
    assert(typeof endpoint[key] === "string" && endpoint[key].length > 0, `${path}.${key} is required`);
  }
  assert(Array.isArray(endpoint.intents) && endpoint.intents.length > 0, `${path}.intents is required`);
  assert(endpoint.method === endpoint.method.toUpperCase(), `${path}.method must be uppercase`);
  for (const [group, direction] of Object.entries(endpoint.params || {})) {
    assert(["body", "query", "path", "header", "multipart"].includes(group), `${path}.params has unsupported group ${group}`);
    for (const mode of ["required", "optional"]) {
      for (const [j, param] of (direction?.[mode] || []).entries()) {
        const pp = `${path}.params.${group}.${mode}[${j}]`;
        unknownKeys(param, PARAM_FIELDS, pp);
        for (const key of ["name", "type", "intents"]) assert(param[key] !== undefined, `${pp}.${key} is required`);
        assert(Array.isArray(param.intents) && param.intents.length > 0, `${pp}.intents must be non-empty`);
      }
    }
  }
}

assert(Array.isArray(doc.semantics.supported_intents) && doc.semantics.supported_intents.length > 0,
  "semantics.supported_intents must be a non-empty list");
unknownKeys(doc.semantics.signal_mapping || {}, MAPPING_SIGNAL_FIELDS, "semantics.signal_mapping");
const endpointIntents = new Set(doc.endpoints.flatMap(e => e.intents || []));
const supported = new Set(doc.semantics.supported_intents);
for (const intent of supported) assert(endpointIntents.has(intent), `supported intent ${intent} has no endpoint`);
for (const intent of endpointIntents) assert(supported.has(intent), `endpoint intent ${intent} missing from semantics.supported_intents`);
assert(supported.size === 1 && supported.has(INTENT), "expected exactly the canonical Mission 10 Intent");

const intentResponse = await fetch(`${NODE}/engine/v1/intents/${encodeURIComponent(INTENT)}`);
assert(intentResponse.ok, `canonical Intent lookup failed: HTTP ${intentResponse.status}`);
const intentDoc = await intentResponse.json();
assert(intentDoc.lifecycle?.state === "active", "canonical Intent is not active");
const requiredParams = new Set((intentDoc.request?.params || []).filter(p => p.required).map(p => p.name));
const answerFields = new Set((intentDoc.response?.fields || []).map(f => f.name));
for (const name of ["task", "result"]) assert(requiredParams.has(name), `Intent missing required param: ${name}`);
for (const name of ["verdict", "reason", "score"]) assert(answerFields.has(name), `Intent missing answer field: ${name}`);
for (const name of ["task", "result"]) {
  const item = doc.endpoints[0].params?.body?.required?.find(p => p.name === name);
  assert(item && item.intents.includes(INTENT), `YAML does not require/map ${name} for ${INTENT}`);
  assert(typeof item.description === "string" && item.description.includes("4,500 characters"),
    `endpoint param ${name} must document the 4,500-character cap`);
}
const map = doc.intent_mapping?.[INTENT];
assert(map?.endpoint === doc.endpoints[0].path, "intent_mapping endpoint does not match declared endpoint");
for (const name of ["task", "result"]) assert(map.input?.[name]?.from === name, `intent_mapping input ${name} is wrong`);
for (const name of ["verdict", "reason", "score"]) assert(map.output?.[name]?.path === name, `intent_mapping output ${name} is wrong`);
assert(doc.semantics.signal_mapping?.label_field === "verdict", "signal_mapping.label_field must be verdict");
assert(doc.semantics.signal_mapping?.reason_field === "reason", "signal_mapping.reason_field must be reason");

const slugUrl = `${NODE}/engine/validator/v1/miners/${SLUG}`;
const slugResponse = await fetch(slugUrl);
const slugBodyText = await slugResponse.text();
let slugBody;
try { slugBody = JSON.parse(slugBodyText); } catch { slugBody = slugBodyText.slice(0, 1200); }
const slugAvailable = slugResponse.status === 404 &&
  (typeof slugBody === "object" ? /miner not found/i.test(slugBody.error || "") : false);
assert(slugAvailable, `slug availability could not be confirmed safely (HTTP ${slugResponse.status})`);

const minerListResponse = await fetch(`${NODE}/api/miners`);
assert(minerListResponse.ok, `miner catalogue lookup failed: HTTP ${minerListResponse.status}`);
const minerList = await minerListResponse.json();
assert(Array.isArray(minerList), "unexpected /api/miners payload");
const currentSlugMatch = minerList.find(m => m.slug === SLUG);
assert(!currentSlugMatch, "slug already appears in current active miner catalogue");

const chain = createPublicClient({ chain: sepolia, transport: http(RPC, { timeout: 20_000 }) });
const abi = parseAbi([
  "function usdcToken() view returns (address)",
  "function machinaToken() view returns (address)",
  "function minerBondParams() view returns (uint256,uint256,uint256,uint256,uint256)",
  "function quoteMinerBond(uint256 n) view returns (uint256,uint256)",
  "function isCanonicalIntent(string intent) view returns (bool)",
]);
const [chainId, usdc, machina, bondParams, oneIntentBond, canonicalOnChain] = await Promise.all([
  chain.getChainId(),
  chain.readContract({ address: DIAMOND, abi, functionName: "usdcToken" }),
  chain.readContract({ address: DIAMOND, abi, functionName: "machinaToken" }),
  chain.readContract({ address: DIAMOND, abi, functionName: "minerBondParams" }),
  chain.readContract({ address: DIAMOND, abi, functionName: "quoteMinerBond", args: [1n] }),
  chain.readContract({ address: DIAMOND, abi, functionName: "isCanonicalIntent", args: [INTENT] }),
]);
assert(chainId === 11155111, `wrong chain id: ${chainId}`);
assert(usdc.toLowerCase() === EXPECTED_USDC.toLowerCase(), `USDC contract mismatch: ${usdc}`);
assert(machina.toLowerCase() === ZERO.toLowerCase(), `unexpected MACHINA token configured: ${machina}`);
assert(canonicalOnChain, "Intent is not canonical according to the Sepolia Diamond");
const quotedUsd = BigInt(oneIntentBond[0]);
const quotedUsdc = BigInt(oneIntentBond[1]);
assert(quotedUsd > 0n && quotedUsd === quotedUsdc, "one-intent bond quote is unexpected");

const report = {
  checked_at: new Date().toISOString(),
  yaml: {
    path: YAML_PATH,
    sha256: yamlHash,
    immutable_hosted_url: YAML_URL,
    hosted_sha256: hostedYamlHash,
    hosted_bytes_match: hostedYamlHash === yamlHash,
    slug: doc.slug,
    schema_static_checks: "passed against current official field reference",
    endpoint: { path: doc.endpoints[0].path, method: doc.endpoints[0].method, intents: doc.endpoints[0].intents },
    supported_intents: doc.semantics.supported_intents,
    input_max_length_each: 4500,
    rate_limit_per_sec: doc.rate_limit_per_sec,
    daily_account_quota: {
      value: quota.value_num,
      window_seconds: quota.window_seconds,
    },
  },
  live_node: {
    intent: INTENT,
    active: intentDoc.lifecycle.state === "active",
    class: intentDoc.class,
    request_params: intentDoc.request.params,
    answer_fields: intentDoc.response.fields,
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
    one_intent_bond_usdc_base_units: quotedUsdc.toString(),
    one_intent_bond_usdc: Number(quotedUsdc) / 1e6,
    one_intent_min_price_usdc_base_units: "10000",
    canonical_intent_on_chain: canonicalOnChain,
    transaction_sent: false,
    wallet_required_for_this_preflight: false,
  },
  validation_endpoint: {
    url: VALIDATION_URL,
    status: validationStatus,
    http_status: validationResponse.status,
    content_type: validationContentType,
    final_url: validationResponse.url,
    valid: validation?.valid ?? null,
    slug: validation?.slug ?? null,
    endpoint_results: (validation?.results || []).map(({ path, method, status, success, latency_ms }) => ({ path, method, status, success, latency_ms })),
    diagnostic: validationDiagnostic,
    wallet_required_for_public_api: false,
    note: validationStatus === "passed"
      ? "Official public Telegraph API validation and live endpoint sandbox test completed."
      : "Public URL did not return JSON; authenticated Earn UI sandbox validation remains necessary.",
  },
  remaining: [
    ...(validationStatus === "passed" ? [] : ["Complete authenticated Earn UI endpoint sandbox validation; the public API URL redirected to the Earn dashboard"]),
    "Review the final fee address and registering wallet",
    "Approve the exact quoted test-USDC bond only after owner approval",
    "Pay Sepolia gas and register on-chain",
    "Wait for node-side per-intent validation and activation",
    "Run a real mission-related paid Telegraph MCP request after activation",
    "Record the 2–5 minute demo and submit the official entry",
  ],
};

console.log(JSON.stringify(report, null, 2));
const outputPath = process.env.GHOSTCAP_REGISTRATION_PREFLIGHT_OUTPUT;
if (outputPath) {
  await mkdir(dirname(outputPath), { recursive: true });
  await writeFile(outputPath, JSON.stringify(report, null, 2) + "\n", "utf8");
}
