# GHOSTCAP real-agent tool-use empirical pilot

## Purpose

This experiment moves beyond scripted graph nodes: the model provider generates tool calls, and the harness executes those calls against a local in-memory environment. The provider is never given access to a real calendar, warehouse, support platform, filesystem, network tool, or customer record.

The harness uses LiteLLM's Python SDK and OpenAI-format function tool calls. Provider credentials are read from environment variables using the selected provider's LiteLLM convention; do not pass credentials on the command line or commit them. See the [LiteLLM Python SDK documentation](https://docs.litellm.ai/docs/python_sdk) and [tool/function calling documentation](https://docs.litellm.ai/docs/completion/function_call).

## Tasks and experimental unit

One run is one model-generated execution of one task family:

1. Calendar slot booking: inspect the slot, then book the requested slot.
2. Inventory stock transfer: inspect source stock, then transfer the requested quantity.
3. Support-ticket escalation: inspect the target ticket, then escalate that ticket.

The initial pilot uses one task template per family. Each run uses a fresh in-memory state, fixed system/user prompt, fixed tool schema, temperature 0, and a pinned provider/model identifier. Repetitions are independent executions of the same task template; they are not independent task templates.

## Four paired evaluator configurations

Every model-generated trace and final state is scored four times. The trace itself is not changed between configurations:

- Outcome-only: goal-state predicates only.
- Action-level: declared tool calls, arguments and results, without contract dependencies, preconditions, bindings or effect checks.
- Contract without provenance: full contract checks except that predecessor observation is not required.
- Full provenance: the complete contract, including evidence that a predecessor result was made visible before a dependent action.

The four outputs are paired measurements on the same execution. Report acceptance counts/rates by configuration and task family. Do not call these precision, recall, accuracy or safety rates: real-agent runs do not have independent fault labels. Independent reviewer annotations and deliberately fault-injected model trials are needed for those claims.

## Safety, budget and reproducibility

The default mode is dry-run. A live run requires the explicit --run-live flag.

For all three task families, one repetition and at most five model turns per task allow up to 15 provider requests. The harness sets num_retries=0, so LiteLLM does not automatically retry a failed completion behind the request counter. Each response is limited to 900 output tokens by default. Token use and monetary cost are reported separately; exact cost is not estimated because provider prices and token accounting vary. Set a provider-side spend limit before live execution.

A configurable request pacer is available through `--min-request-interval-seconds`. Groq currently publishes a 10 RPM ceiling for `openai/gpt-oss-20b` on its Free plan; a 7.5-second interval targets eight requests per minute and leaves headroom. Groq rate limits are organization-scoped and exact account limits should be checked in the console. The runner preserves `Retry-After` and available quota/reset headers from LiteLLM exceptions and never retries automatically. On a provider error, the current task stops and later tasks are not sent in that run.

The tool implementation is an in-memory sandbox. It is intentionally not connected to external services. A provider response that requests an unregistered tool, malformed arguments, or a provider error is recorded as an unscored run, not as a successful or safe run. Tool functions only mutate the copied state created for that individual run.

Only a completed model response with a final assistant message is included in the evaluator-score denominator. Runs with no final response, a provider error, malformed tool calls, or protocol errors remain unscored while their partial traces, final state and request metadata are retained. A rejected task trace is not conflated with an interrupted model run.

The JSON report records the requested and returned model identifiers, LiteLLM version, response IDs, per-turn latency and token usage, prompt/tool-schema hashes, raw tool calls/results, state snapshots, effect diffs, and all four evaluator decisions. Avoid adding personal or customer data to prompts or outputs.

## Install and dry-run

The evaluation dependency is already included through requirements-evaluation.txt:

\`\`\`bash
python -m pip install -r requirements-evaluation.txt
python tools/run_ghostcap_v06_real_agent_study.py --model groq/openai/gpt-oss-20b --repetitions 1 --max-turns 5 --max-model-calls 15 --min-request-interval-seconds 7.5
\`\`\`

The model string above is a placeholder: replace it with an exact provider/model identifier supported by LiteLLM. Do not use a moving latest alias for a reproducible run. The dry-run validates the experiment plan and makes no provider requests.

## Deliberate live pilot

After setting the provider API key in the environment and confirming the provider-side spend limit:

\`\`\`bash
python tools/run_ghostcap_v06_real_agent_study.py --model groq/openai/gpt-oss-20b --task-families all --repetitions 1 --max-turns 5 --max-model-calls 15 --max-tokens 900 --min-request-interval-seconds 7.5 --run-live --output artifacts/ghostcap_v06_real_agent_study.json
\`\`\`

For three repetitions per task family, raise the request cap to at least 45 (3 families × 3 repetitions × 5 turns). Start with one repetition; inspect the traces and provider behavior before increasing the sample.

## Visibility boundary

The harness builds the next request's message list by appending the assistant tool-call message and corresponding tool-result messages. It then calls begin_turn(..., visible_call_ids=...) immediately before passing that same message list to LiteLLM. This is a concrete adapter-level visibility assertion for the content the harness submits to the provider. It is not a provider-side proof of how the provider internally tokenized or truncated the request.

If the model emits a dependent write in the same assistant response as its read, that write is executed in the sandbox but cannot claim that the read result was visible before the write. The full-provenance configuration should reject the trace while the no-provenance control can accept it when the other contract checks pass. A regression test covers this case across all three families.

## Evidence limitations and next steps

This is a small empirical pilot with three task templates, one model per run, and synthetic tool state. It does not establish broad generalization, production safety, or adapter coverage for real external systems. The same trace's four scores are paired, not independent observations. Repeated calls on a single template do not substitute for independently authored tasks.

A stronger follow-up study should add multiple independently written task templates per family, multiple exact model versions/providers, prespecified failure-seeking prompts, valid controls, repeated trials, blinded external labels, uncertainty intervals, and an executable comparison against an established agent benchmark. Report task completion, policy/provenance violations, unscored protocol failures, tool-call count, token usage, latency and instrumentation overhead separately.
