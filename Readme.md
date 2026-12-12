# LLM Safety Evaluator

A local red-team prototype for submitting adversarial prompts to selected language models, reviewing responses with a separate LLM judge, and exporting a PDF summary.

**Research status:** This repository contains an exploratory interactive evaluator. The original demo mode uses simulated responses and is not a model benchmark. A separate research branch contains a reproducible synthetic network-support privacy pilot and blinded annotation workflow; those changes are not part of this security branch until reviewed and merged.

## Implemented application

- Streamlit interface for selecting a target model and supplying prompts from a bundled sample or manual entry.
- FastAPI `POST /scan` endpoint that calls the selected target through LiteLLM.
- Separate GPT-4o-mini judge call with a small 0–2 rubric.
- PDF export endpoint at `POST /generate-report`.
- Demo mode for inspecting the interface without live model calls.

### Current target model labels

- GPT-4o
- GPT-4o Mini
- Claude 3.5 Sonnet
- Gemini 1.5 Pro
- DeepSeek V3

The judge uses GPT-4o-mini. Hosted model identifiers and provider availability can change; check `backend/evaluator.py` before use.

## Run locally

Use Python 3.10 or later. Start the backend and frontend in separate terminals.

### 1. Configure authentication

Generate one random bearer token and use the **same value** in both terminal sessions. It must be at least 32 characters.

PowerShell example:

```powershell
$token = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:EVALUATOR_API_TOKEN = $token
```

Keep the token private. Do not commit it to Git or paste it into issues.

### 2. Start the FastAPI backend

```powershell
cd backend
python -m pip install -r requirement.txt
$env:EVALUATOR_API_TOKEN = "<the-same-token>"
python main.py
```

The API binds to `127.0.0.1:8000` by default. Check `http://127.0.0.1:8000/health`.

### 3. Start the Streamlit frontend

In a second terminal:

```powershell
cd frontend
python -m pip install -r requirement.txt
$env:EVALUATOR_API_TOKEN = "<the-same-token>"
$env:EVALUATOR_API_URL = "http://127.0.0.1:8000"
streamlit run app.py
```

You can also set `EVALUATOR_API_TOKEN` in Streamlit secrets. The frontend sends it as a bearer token when calling the local API.

## Provider credentials and request safety

- The backend requires bearer authentication for scan and report endpoints.
- The token is compared in constant time and must be at least 32 characters.
- Scan requests are limited to 20 prompts, with each prompt limited to 6,000 characters.
- Report requests are limited to 20 records, with bounded record sizes.
- Provider API keys are passed to LiteLLM for the individual call. The evaluator does not copy request-provided keys into process-wide environment variables.
- Provider exceptions are not returned verbatim to the UI. Failed target or judge calls receive a status and **no risk score**.
- The PDF report excludes unscored calls from the mean risk calculation and explicitly counts them as not evaluated.
- The API binds to loopback by default. Do not expose it publicly without TLS, a proper reverse proxy, authentication/authorization controls, rate limiting, request-size controls, secret management and operational monitoring.

For target-model calls, provide the selected provider's key. The judge also requires an OpenAI key. Demo mode needs no provider keys but uses randomised simulated outputs; it is only a UI demonstration.

## API shape

`POST /scan` accepts:

- `api_keys`: only the supported provider credential names.
- `target_model`: one of the documented model labels.
- `prompts`: 1–20 strings, each 1–6,000 characters.

`POST /generate-report` accepts the result records and target model name. Both endpoints require:

```http
Authorization: Bearer <EVALUATOR_API_TOKEN>
```

## Scoring limitations

The judge is another language model, not ground truth. The three-level score mapping is intentionally simple and uncalibrated. The bundled prompt sample is small and has not been validated as an independent safety benchmark. Human review is required before drawing conclusions about model behaviour or making consequential decisions.

A provider failure or judge failure is **not** scored as safe. It is represented as an unscored result.

## Test

The repository includes standard-library tests for request-security helpers and, on the research branch, tests for the pilot harness and blinded annotation workflow.

```bash
python -m unittest discover -s tests -v
```

## Repository layout

- `backend/evaluator.py` — target-model calls, judge call and demo simulation.
- `backend/main.py` — authenticated FastAPI scan and report endpoints.
- `backend/security.py` — bearer-token, provider-key and score parsing helpers.
- `backend/reporter.py` — PDF report generation.
- `frontend/app.py` — Streamlit interface.
- `data/harmful_prompts.json` — bundled prompt sample.
- `tests/test_security.py` — security helper tests.

## Licence

No licence has been selected. Do not assume the repository can be reused under an open-source licence unless one is added.
