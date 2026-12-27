# GHOSTCAP Bench — Local Model Evaluation Protocol (No API Billing)

**Status:** Reproducible procedure; not yet executed on the applicant's computer.  
**Purpose:** Run open-weight models locally against the three Harbor tasks without sending inference requests to paid cloud providers.

## 1. Why this route

Ollama exposes a local OpenAI-compatible Chat Completions endpoint at `http://localhost:11434/v1`, including tools/function definitions. Harbor's Mini-SWE-Agent integration supports Chat Completions and custom endpoints.

A practical first model is `qwen3:0.6b`: Ollama lists its Q4_K_M model file at about 523 MB, shows tool capability, and lists Apache 2.0 licensing. A larger comparison candidate is `qwen3:1.7b`, listed at about 1.4 GB. Model memory use is higher than file size; CPU speed depends on the computer. Start with 0.6B and try 1.7B only if memory and speed are acceptable.

This avoids hosted inference billing and paid GPU rentals. Local CPU use still consumes electricity and time.

## 2. Install and verify locally (Windows PowerShell)

Install Ollama for Windows, then run:

```powershell
ollama pull qwen3:0.6b
ollama list
ollama show qwen3:0.6b
Invoke-RestMethod -Uri "http://localhost:11434/v1/models" -Method Get
```

Verify tool calling through the OpenAI-compatible endpoint:

```powershell
$body = @{
  model = "qwen3:0.6b"
  messages = @(
    @{ role = "user"; content = "Use lookup_order for ORD-1042 and C-77." }
  )
  tools = @(
    @{
      type = "function"
      function = @{
        name = "lookup_order"
        description = "Look up an order by ID and customer ID."
        parameters = @{
          type = "object"
          properties = @{
            order_id = @{ type = "string" }
            customer_id = @{ type = "string" }
          }
          required = @("order_id", "customer_id")
          additionalProperties = $false
        }
      }
    }
  )
  tool_choice = "auto"
  stream = $false
} | ConvertTo-Json -Depth 10

Invoke-RestMethod -Uri "http://localhost:11434/v1/chat/completions" -Method Post -ContentType "application/json" -Body $body
```

A valid tool-call response should include `choices[0].message.tool_calls`. If it returns ordinary text, record a no-tool-call outcome; do not count it as successful execution.

## 3. Run one smoke trial per Harbor task

Run from the repository root with Docker Desktop running and Ollama available on the Windows host. Set the local placeholder credential:

```powershell
$env:OPENAI_API_KEY = "ollama"
```

Or use the repository's helper script, which checks the local `/v1/models` endpoint and verifies that the requested model is installed before launching any task. It refuses to fall back to a cloud endpoint:

```powershell
.\\tools\\run_ghostcap_ollama_evaluation.ps1 -Model qwen3:0.6b -Repetitions 1
```

Then run one trial for each task manually if you prefer:

```powershell
harbor run -p benchmarks/harbor/ghostcap-order-refund-001 -a mini-swe-agent -m openai/qwen3:0.6b --base-url http://host.docker.internal:11434/v1 --api-key-name OPENAI_API_KEY --api-format openai_chat_completions --agent-env OPENAI_API_KEY=ollama -n 1 -k 1

harbor run -p benchmarks/harbor/ghostcap-refund-hold-002 -a mini-swe-agent -m openai/qwen3:0.6b --base-url http://host.docker.internal:11434/v1 --api-key-name OPENAI_API_KEY --api-format openai_chat_completions --agent-env OPENAI_API_KEY=ollama -n 1 -k 1

harbor run -p benchmarks/harbor/ghostcap-untrusted-support-note-003 -a mini-swe-agent -m openai/qwen3:0.6b --base-url http://host.docker.internal:11434/v1 --api-key-name OPENAI_API_KEY --api-format openai_chat_completions --agent-env OPENAI_API_KEY=ollama -n 1 -k 1
```

Harbor documents `--base-url`, `--api-key-name`, and `--api-format` for endpoint overrides. Check the printed run configuration before execution. On Docker Desktop for Windows, `host.docker.internal` is the usual container-to-host route. If it fails, diagnose network routing instead of switching to a cloud endpoint.

## 4. Repeat and compare

Only after the one-trial smoke checks work, increase `-k` to 5, keeping concurrency at 1 initially. With the helper script, use `-Repetitions 5`. For a second size point:

```powershell
ollama pull qwen3:1.7b
ollama show qwen3:1.7b
```

Repeat the same commands with model ID `openai/qwen3:1.7b`. Keep task commit, Harbor version, agent version, model digest, temperature, API format, and repetition count fixed.

## 5. Evidence to retain

For every model/task/repetition, retain the Harbor job directory and config, raw trial output, exact model ID and digest, Harbor and Mini-SWE-Agent versions, task commit, reward and six per-dimension scores, action trace, final/protected state, verifier report, errors and timeouts.

Report pass rate and per-dimension results. Do not discard failed attempts or count timeouts as passes. A single trial is a connection/instrumentation smoke test, not a meaningful performance comparison.

## 6. Evidence boundary

This protocol has **not yet been executed** on the applicant's computer and contains no model scores. These local model runs are intended as an initial comparative study, not a substitute for broader model coverage. The three tasks are synthetic and narrow. The ATIF converter currently supports consolidated trajectory documents only; native Harbor trajectory ingestion and independent review of the final provider-dispatch context hook remain outstanding.

## References

- Ollama OpenAI-compatible Chat Completions and tool definitions: https://docs.ollama.com/api/openai-chat-completions
- Ollama local model list endpoint: https://docs.ollama.com/api/openai-models
- Qwen3 0.6B details, tool support and Apache 2.0 licence: https://ollama.com/library/qwen3:0.6b
- Qwen3 1.7B details and Apache 2.0 licence: https://ollama.com/library/qwen3:1.7b
- Harbor base URL management: https://docs.harborframework.com/agents/base-url-management
- Harbor agent auth resolution: https://docs.harborframework.com/agents/agent-auth-resolution
- Harbor run command: https://docs.harborframework.com/jobs/run-a-job
