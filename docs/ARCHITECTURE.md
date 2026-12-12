# Architecture

## Research evaluation path

```mermaid
flowchart TD
    A[20 synthetic network-support cases] --> B[Validate cases]
    B --> C[Seeded schedule]
    C --> D1[Full context]
    C --> D2[Redacted context]
    C --> D3[Minimal context]
    D1 --> E[LiteLLM provider adapter]
    D2 --> E
    D3 --> E
    E --> F[Model response]
    F --> G[Exact and normalised canary matching]
    F --> H[Lexical helpful-signal coverage]
    G --> I[Per-run records]
    H --> I
    I --> J[Condition summaries and paired comparisons]
    I --> K[Optional stored synthetic responses]
    K --> L[Blinded annotation bundle]
    L --> M[Independent annotators]
    M --> N[Agreement and adjudication]
```

## Interactive prototype path

```mermaid
flowchart TD
    A[Streamlit UI] -->|Bearer token| B[FastAPI local API]
    B --> C[Request validation]
    C --> D[SafetyEvaluator]
    D --> E[Target model via LiteLLM]
    E --> F[Judge model via LiteLLM]
    F --> G[Strict score parser]
    G --> H[Scored or explicitly unscored result]
    H --> I[PDF reporter]
    I --> A
```

## Model routing

The interactive application uses LiteLLM provider aliases for OpenAI, Anthropic, Gemini, DeepSeek and xAI. The evaluator maintains the friendly-label to alias mapping in `backend/evaluator.py`; the API allowlist is in `backend/security.py`. Provider-managed `-latest` aliases may change targets, so research records should capture the resolved model version.

## Trust boundaries

- Provider credentials are submitted to the local API for each request and passed to LiteLLM for that call. They should not be stored in source files or logs.
- The local API binds to loopback by default and authenticates scan/report routes with a bearer token.
- Prompts, context values and model responses are untrusted data. The research harness does not use real subscriber information.
- Provider and judge failures are unscored; they are not interpreted as safe responses.
- The human annotation coordinator key is separate from the blinded bundle and must never be distributed to annotators.

## Important limitations

The privacy harness detects literal and normalised matches to planted synthetic canaries. It does not prove information-flow safety or reliably identify inferred, paraphrased or unlisted partial disclosure. Helpful-signal coverage is a lexical proxy, not an accuracy metric.
