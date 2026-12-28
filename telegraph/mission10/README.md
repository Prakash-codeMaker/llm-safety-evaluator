# GHOSTCAP Mission 10 — General Judge Setup

The provider uses a three-layer evaluation path:

1. Deterministic checks for explicit, machine-testable requirements (exact output, arithmetic, JSON schema, counts, ordering, and related constraints).
2. A two-model LLM judge for open-ended task/result pairs, enabled only when a judge API credential is configured.
3. GHOSTCAP v0.6 contract/trace verification for instrumented tool-use workflows.

## Enable broad task coverage

The Render service supports Groq's OpenAI-compatible Chat Completions API.

In the Render service dashboard, open **Environment** and add:

| Variable | Value |
|---|---|
| \`GROQ_API_KEY\` | Your private Groq API key |
| \`GROQ_JUDGE_MODEL\` | \`openai/gpt-oss-120b\` (default; optional) |
| \`GROQ_REVIEW_MODEL\` | \`qwen/qwen3.8-27b\` (default; optional) |

Only the API key is required. The two model IDs default to separate models. Do not put the key in Git, a pull request, a YAML manifest, or a chat message. Add it directly to Render's private environment settings and let Render redeploy.

An alternative OpenAI-compatible provider can be configured with all four variables:

- \`EVAL_JUDGE_API_KEY\`
- \`EVAL_JUDGE_BASE_URL\` (HTTPS base URL, for example \`https://api.example.com/v1\`)
- \`EVAL_JUDGE_MODEL\`
- \`EVAL_REVIEW_MODEL\`

When \`GROQ_API_KEY\` is set, the Groq configuration takes precedence.

## How the general judge decides

Each open-ended task makes two judge requests with different models and independently framed prompts. The models must agree and both must report confidence of at least 0.80 before the provider returns a model-judged pass or fail.

- Two agreeing high-confidence passes return \`satisfies\`, score 8.5, and a reason beginning \`JUDGED_PASS\`. This is a model judgment, not instrumental verification.
- Two agreeing high-confidence failures return \`fails\`, score 0.
- Disagreement, low confidence, provider failure, or missing evidence returns \`partially_satisfies\`.
- If a judge says current/external facts need checking or a real-world action needs execution telemetry, the provider abstains until that evidence is supplied.

A model-only pass is capped at 8.5. Fully instrumented GHOSTCAP strict passes can score 10. Deterministic, explicit checks keep their existing behavior and do not call the LLM judges.

## Free-plan limits and cost control

Groq's published free-plan table currently lists limits for both default models. The limits are account-level and may change; check the live limits in the Groq console before using the miner. The provider makes two model calls per open-ended task, so open-ended evaluations consume requests against both model quotas. Deterministic and structured GHOSTCAP trace evaluations do not use these judge calls.

Keep the Groq account on its Free plan unless paid usage is intentionally approved. A rate-limit response or provider outage produces an unscored partial result; the miner does not silently switch to a paid model or downgrade evidence requirements.

## Data and evidence boundaries

Enabling the judge sends the supplied task and candidate result to the selected model provider. Do not send credentials, private keys, personal data, or confidential customer information unless the data owner has authorised that processing.

A language model judge cannot by itself establish the truth of a current external fact, that code was executed, or that a real-world side effect occurred. Include references, expected outputs, test results, or instrumented GHOSTCAP trace evidence where appropriate. Missing evidence remains unverified.

## Tests

Run the focused suite:

\`\`\`bash
python -m unittest discover -s tests -p 'test_mission10_general_judge.py' -v
python -m unittest discover -s tests -p 'test_mission10_task_quality.py' -v
python -m unittest discover -s tests -p 'test_mission10_ghostcap_miner.py' -v
\`\`\`


## Wallet-free Telegraph network-usage proof

A no-local-wallet account-backed route is documented in [WALLET_FREE_MCP_EVIDENCE.md](WALLET_FREE_MCP_EVIDENCE.md). It uses an Anjoman email/Google account API key with the official Telegraph MCP server, and an explicitly manual workflow capped at one $0.01 ask. Do not place `TELEGRAPH_API_KEY` in Git; store it as a GitHub Actions secret named `TELEGRAPH_API_KEY` only after creating the account key. The workflow file is `.github/workflows/telegraph-account-mcp-evidence.yml` and becomes dispatchable after merge to the default branch.

A time-coded recording plan is in [DEMO_SCRIPT.md](DEMO_SCRIPT.md). It deliberately distinguishes free MCP discovery, account-backed paid MCP consumption, and a paid request actually routed to the GHOSTCAP miner; these are separate proof levels.

## Mission 10 evaluation-pool candidate material

A candidate JSONL set for `TASK_EXECUTION_QUALITY_GENERAL` is in [evalpool/task_execution_quality_general.synthetic.jsonl](evalpool/task_execution_quality_general.synthetic.jsonl). It contains 26 distinct preference pairs across successful execution, verified failure and evidence-based partial completion. The cases focus on observable prerequisites, tool-result visibility, side-effect annotations, protected state, duplicate writes, exact schemas, idempotent retries, approval gates and honest reporting.

**Provenance and submission status:** these are generated synthetic fixtures, each explicitly labelled `provenance.source_kind: synthetic`. The live Anjoman rules classify that provenance as unverified. The local validator checks the current JSONL shape, required `truth`, distinctness, prompt uniqueness and the `verdict` / `reason` / numeric `score` response structure; it does not establish that labels are externally verified or that the node will admit the rows. No network upload or wallet signature is included. Run `python tools/validate_mission10_evalpool.py` and independently review the examples before signing or submitting.

## Live pool readiness and prompt-window controls

The node's evaluation judge reads only the first 400 characters of each `prompt` and first 700 characters of each `truth`. Every candidate row is now kept within those windows so the task constraints and execution evidence are not silently truncated. The pool also requires at least three distinct eligible contributors before questions are used; one contributor's upload alone cannot activate ranking. See [the live evaluation-pool status rules](https://anjoman.ai/docs/scoring/contribute-evaluation-data#checking-your-rows).

The CI preflight `tools/telegraph_evalpool_status_preflight.py` performs a read-only GET of the public status endpoint and saves `artifacts/telegraph_evalpool_status.json`. It reports the contributor threshold and active/frozen snapshots; it never uploads or signs anything. Network unavailability is recorded as unavailable rather than treated as a successful status read.

## Prepare an unsigned evaluation-pool signing request

After your own wallet is ready, create the exact request body hash, a fresh nonce and the EIP-191 message to sign with:

```bash
python tools/prepare_mission10_evalpool_upload.py --submitter 0xYOUR_SEPOLIA_ADDRESS --output artifacts/evalpool-signing-request.json
```

The script validates the local JSONL, hashes its exact bytes and prints the message for `personal_sign`. It does not read a private key, sign, upload, or expose a signature. Sign only with the wallet whose address you intend to credit; then use the exact same file bytes, nonce, intent and chain ID when uploading. A new nonce and signature are required if the body changes. The 3-contributor activation threshold still applies.

The validator also applies a local normalized Levenshtein pre-check at the published 85% similarity threshold. The live node's own near-duplicate check remains authoritative; this local algorithm is an early warning only.

## Choosing the next pool by live competition density

`tools/telegraph_competition_inventory.py` reads the live canonical intent catalogue and, for existing candidate intents, the public miner counts and per-intent EVAL-pool status. It sorts candidates by live miner count and eligible pool size to highlight potentially underserved intent areas. This is a read-only snapshot, not a prediction of prize odds: quality, evidence, scope fit and a real signed contribution still determine eligibility.

## Second canonical capability: LLM output evaluation

The same hosted service now exposes `POST /evaluate-output` for `LLM_OUTPUT_EVALUATION_GENERAL`. It judges factual fidelity, citation-to-claim support, hallucinations, completeness and safety against the supplied task and reference material. The canonical response is `rating` (Excellent / Good / Acceptable / Poor / Fails), numeric `score` (0–10), and string arrays `strengths` and `errors`. Only `rating` is the on-chain signal; the remaining fields are off-chain detail fields. The task-execution path similarly maps only `verdict` on-chain; `reason` and `score` remain off-chain.

This path shares the same two-model free-plan quota with task-quality evaluation. It never invents missing source material: missing evidence, judge disagreement or provider failure produce an explicit `Acceptable` / `NOT_VERIFIED` result rather than a false pass. Do not interpret a model-only Excellent/Good as independent external fact verification.

The combined Miner YAML now supports two distinct canonical Intent paths: `/evaluate` for task execution and instrumented traces, and `/evaluate-output` for model-output quality. Each endpoint has its own intent, input names and response mapping. Both are independently covered by local schema tests; the hosted smoke checks the secondary endpoint's reachability and response envelope without consuming judge-model calls.
