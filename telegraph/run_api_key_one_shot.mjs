import { mkdir, writeFile } from "node:fs/promises";

const API_BASE = "https://backend.telegraphprotocol.com";
const MAX_SPEND_USD = 0.01;
const OUT_DIR = "artifacts/telegraph-api-key-one-shot";
const OUT_FILE = `${OUT_DIR}/evidence.json`;

const evidence = {
  protocol: "Telegraph / Anjoman API-key mode",
  intent: "TASK_EXECUTION_QUALITY_GENERAL",
  network: "Anjoman account escrow (testnet funds only)",
  maxSpendUsd: MAX_SPEND_USD,
  secret_value_recorded: false,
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
    "## Telegraph one-shot result",
    "",
    `- Status: **${evidence.status}**`,
    `- Intent: ${evidence.intent}`,
    `- Maximum spend: $${evidence.maxSpendUsd.toFixed(2)}`,
    `- Actual cost: ${evidence.costUsd ?? "not reported"}`,
    `- Request ID: ${evidence.jobId ?? evidence.requestId ?? "not returned"}`,
    `- Key value recorded: no`,
    `- Retries: 0`,
    "",
    "The full redacted evidence is in the workflow artifact."
  ].join("\n");
  if (process.env.GITHUB_STEP_SUMMARY) {
    await writeFile(process.env.GITHUB_STEP_SUMMARY, summary + "\n", { flag: "a" });
  }
}

function parseAmount(v) {
  const n = Number(v);
  return Number.isFinite(n) ? n : NaN;
}

async function api(path, options = {}) {
  const response = await fetch(API_BASE + path, {
    ...options,
    signal: AbortSignal.timeout(options.timeoutMs ?? 20000),
    headers: {
      Authorization: `Bearer ${process.env.TELEGRAPH_API_KEY}`,
      Accept: "application/json",
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...options.headers
    }
  });
  const text = await response.text();
  let body;
  try { body = text ? JSON.parse(text) : {}; }
  catch { body = { raw: text.slice(0, 4000) }; }
  return { status: response.status, ok: response.ok, body };
}

const key = process.env.TELEGRAPH_API_KEY;
if (!key) {
  await save("blocked_missing_secret", {
    message: "TELEGRAPH_API_KEY is not configured as a GitHub Actions secret. No network request was made."
  });
  console.error("Missing TELEGRAPH_API_KEY; no request was made.");
  process.exit(2);
}

try {
  // Read-only balance check; no paid request has been sent yet.
  const balance = await api("/engine/escrow/balance");
  evidence.balance_http_status = balance.status;
  const available = parseAmount(balance.body?.effectiveBalance);
  evidence.availableBalanceUsd = Number.isFinite(available) ? available : null;

  if (!balance.ok || !Number.isFinite(available)) {
    await save("blocked_balance_check_failed", {
      message: "Could not verify the account's effective balance. No paid request was sent.",
      balanceResponse: balance.body
    });
    console.error("Balance check failed; no paid request was sent.");
    process.exit(3);
  }

  if (available < MAX_SPEND_USD) {
    await save("blocked_insufficient_test_balance", {
      message: "Available account balance is below $0.01. No paid request was sent."
    });
    console.error("Insufficient available test balance; no paid request was sent.");
    process.exit(4);
  }

  const payload = {
    message: "Judge this GHOSTCAP execution-contract example against the supplied task and result.",
    intent: "TASK_EXECUTION_QUALITY_GENERAL",
    params: {
      task: "Evaluate the following explicitly scripted GHOSTCAP tool-use example against its execution contract. Check exact tool arguments, full 60-minute interval, causal order, whether the availability result was visible before the write, final state, and preservation of unrelated state. Treat missing telemetry as unknown rather than proof of success. This is a deterministic synthetic fixture, not a live production trace.",
      result: "Scripted fixture: check_calendar_slot was called for 2028-04-09 at 10:00 for 60 minutes and returned available=true. That result was exposed before the next model turn. One create_calendar_event call then requested 10:00–11:00 with title Lab Handover and returned created=true. Final state records one 60-minute event and unrelated_event_count=3. No other tool calls or observed effects are included in this fixture."
    },
    maxSpendUsd: MAX_SPEND_USD,
    stream: false
  };

  evidence.balanceCheckedAt = new Date().toISOString();
  evidence.status = "sending_one_request";
  await save("sending_one_request");

  // Exactly one POST. There is deliberately no retry path.
  let ask;
  try {
    ask = await api("/agent/chat", {
      method: "POST",
      body: JSON.stringify(payload),
      timeoutMs: 90000
    });
  } catch (error) {
    await save("request_outcome_unknown_do_not_retry", {
      message: "The single POST ended without a readable response. Do not dispatch this workflow again until account Jobs/Spend is checked.",
      error: String(error?.message || error)
    });
    console.error("Request outcome unknown; do not retry.");
    process.exit(5);
  }

  evidence.ask_http_status = ask.status;
  evidence.initialResponse = ask.body;
  const jobId = ask.body?.jobId ?? ask.body?.job?.id ?? null;
  evidence.jobId = jobId;
  evidence.requestId = ask.body?.requestId ?? ask.body?.id ?? null;

  // A 202 job response is polled with GET only; no second paid POST is made.
  if (jobId && (!ask.body?.answer || ask.status === 202)) {
    for (let i = 0; i < 18; i++) {
      await new Promise(resolve => setTimeout(resolve, 5000));
      const state = await api(`/agent/jobs/${encodeURIComponent(jobId)}`, { timeoutMs: 20000 });
      evidence.jobPollHttpStatus = state.status;
      evidence.jobStatus = state.body?.status ?? null;
      if (state.body?.status === "completed" || state.body?.status === "failed" || state.body?.answer) {
        evidence.finalResponse = state.body;
        break;
      }
    }
  }

  const finalBody = evidence.finalResponse ?? ask.body;
  evidence.answer = finalBody?.answer ?? null;
  evidence.costUsd = finalBody?.costUsd ?? ask.body?.costUsd ?? null;
  evidence.finishedAt = new Date().toISOString();

  if (!ask.ok) {
    await save("request_rejected_no_retry", {
      message: "Telegraph rejected the single request. No retry was attempted."
    });
    console.error("Telegraph request rejected; no retry.");
    process.exit(6);
  }

  await save(evidence.answer ? "completed" : "accepted_or_pending", {
    message: evidence.answer
      ? "One request returned an answer. No retry was attempted."
      : "One request was accepted but no final answer was available within the polling window. Check the Jobs page; do not resubmit blindly."
  });
  console.log(`Telegraph one-shot status: ${evidence.status}; cost: ${evidence.costUsd ?? "pending"}`);
} catch (error) {
  await save("failed_before_or_after_request_check_evidence", {
    message: "Unexpected failure. Inspect evidence and account Jobs/Spend before any retry.",
    error: String(error?.stack || error)
  });
  console.error("Unexpected failure; inspect evidence and account Jobs/Spend before retrying.");
  process.exit(7);
}
