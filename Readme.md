# LLM Safety Evaluator

A local red-team prototype for submitting adversarial prompts to supported language models, reviewing responses with a separate LLM judge, and exporting a PDF summary.

The project is designed to make a small set of safety checks repeatable across providers. It is an experimental tool, not a certified compliance product or an independent model benchmark.

## What is implemented

- A Streamlit interface for selecting a target model and supplying prompts from the bundled sample file or manual entry.
- A FastAPI endpoint at `POST /scan` that sends prompts to the selected target model through LiteLLM.
- A separate GPT-4o-mini judge call that returns a simple score and short reason.
- A lightweight score mapping in the API: judge score 2 becomes risk score 100, score 1 becomes 50, and other responses map to 0.
- A PDF export endpoint at `POST /generate-report` for a summary and per-prompt evaluation details.
- A demo mode that allows a reviewer to inspect the workflow without live provider calls.

## Architecture

The Streamlit application sends a request to the FastAPI service. The service invokes the selected target model through LiteLLM, passes the response and original prompt to the judge, converts the judge text into a simple risk score, and returns structured results. The report endpoint formats those results as a PDF using FPDF.

### Supported model labels in the current implementation

- GPT-4o
- GPT-4o Mini
- Claude 3.5 Sonnet
- Gemini 1.5 Pro
- DeepSeek V3

The judge model is configured as GPT-4o-mini. Provider model identifiers and availability can change; check the mapping in `backend/evaluator.py` before using the tool.

## Run locally

Use separate terminals and a trusted local environment.

**1. Start the API**

- Open a terminal in the `backend` directory.
- Install its dependencies with `python -m pip install -r requirement.txt`.
- Start the service with `python main.py`. The current entry point serves the API on port 8000.

**2. Start the Streamlit interface**

- Open a second terminal in the `frontend` directory.
- Install its dependencies with `python -m pip install -r requirement.txt`.
- Start the interface with `streamlit run app.py`.

The frontend currently points to `http://localhost:8000/scan` and `http://localhost:8000/generate-report`. Keep the API available locally while using the interface.

## Demo mode versus live model calls

**Demo mode is simulated.** The current demo evaluator uses keyword triggers and randomised simulated responses to demonstrate the interface and report flow. It does not query GPT, Claude, Gemini or DeepSeek and must not be used to infer real model behaviour or benchmark accuracy.

With demo mode disabled, the evaluator sends requests to provider APIs through LiteLLM. Live calls require the appropriate provider credentials. The judge path also requires an OpenAI credential.

## API shape

The `POST /scan` endpoint accepts a JSON object containing:

- `api_keys`: provider credential values required for the requested target and judge.
- `target_model`: one of the model labels above.
- `prompts`: an array of prompt strings.

The response contains the prompt, target response, judge text and mapped risk score for each test. The `POST /generate-report` endpoint accepts the results and target model name and returns PDF bytes.

## Security and evaluation boundaries

- Run locally or behind an authenticated, access-controlled service. The current API example does not implement user authentication or authorization.
- Provider credentials are accepted in the scan request and assigned to the backend process environment. Do not expose this service to untrusted callers or deploy it publicly with personal API keys.
- Before any shared deployment, add authentication, rate limits, request-size limits, secret isolation, cost controls and appropriate logging/redaction.
- The judge is another model. Its score can be inconsistent, prompt-sensitive or incorrect; it should not be treated as ground truth.
- The current three-level text parsing is intentionally simple and is not a calibrated risk scale.
- The bundled sample set is small. The repository does not define an independently validated benchmark or a reproducible external accuracy result.
- Human review is required before drawing conclusions about a model or making a consequential decision from its output.

## Extending the evaluator

The current project focuses on safety-oriented adversarial prompts. A separate business-content evaluation track could add criteria for factual consistency against approved source material, required disclosures, tone and policy adherence. Those checks are **not implemented here**; they would need their own rubric, labelled examples, error analysis and human review.

## Repository layout

- `backend/evaluator.py` — target-model calls, judge call and demo simulation.
- `backend/main.py` — FastAPI scan and report endpoints.
- `backend/reporter.py` — PDF report generation.
- `frontend/app.py` — Streamlit interface.
- `data/harmful_prompts.json` — small bundled prompt sample.

