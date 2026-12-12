# LLM Safety Evaluator

A small research prototype for examining LLM responses to adversarial prompts and, in the new evaluation path, measuring **literal disclosure of synthetic sensitive data under context minimisation** in network-support scenarios.

> **Research status:** The privacy experiment is a runnable pilot protocol, not a completed benchmark. This update adds the harness and tests; it does not claim live-model results. The existing Streamlit/FastAPI app includes a simulated demo mode and should not be interpreted as evidence of model performance.

## What is here

| Component | Purpose | Evidence status |
|---|---|---|
| backend/ and frontend/ | Original LiteLLM, FastAPI and Streamlit prototype | Earlier exploratory implementation; demo responses are simulated |
| evaluation/ | Paired full / redacted / minimal context evaluation for synthetic network-support cases | New, unit-tested harness; live provider runs are the researcher's responsibility |
| tests/ | Offline tests for context construction, scoring, aggregation and error handling | Runs without an API key |
| docs/EXPERIMENT_PROTOCOL.md | Research question, hypotheses, metrics, reproduction steps and limitations | Protocol only; no results claimed |
| docs/INRIA_TRIBE_RESEARCH_NOTE.md | Proposed extension aligned with information-leakage research in network applications | Research plan, not completed work |

## Research direction

The new experiment asks whether reducing the context supplied to a network-support assistant lowers exposure of planted sensitive values while retaining useful troubleshooting signals. It compares three paired conditions for each case:

- **Full context:** every synthetic context field is supplied.
- **Redacted context:** fields declared sensitive are replaced with [REDACTED].
- **Minimal context:** only the case's task-relevant fields are supplied.

The primary metric is exact, case-insensitive canary-string exposure. The secondary metric is lexical coverage of predeclared helpful signals. These are intentionally simple pilot measures: literal and normalised matching still miss semantic or inferred leakage, and lexical coverage is not semantic task quality. Read the full protocol at docs/EXPERIMENT_PROTOCOL.md before interpreting results.

## Run the offline tests

Python 3.10 or later is recommended. The test suite uses only the Python standard library:

    python -m unittest discover -s tests -v

## Run a live privacy experiment

1. Create and activate a virtual environment.
2. Install the evaluation dependency:

       python -m pip install -r requirements-evaluation.txt

3. Configure the credential for your selected LiteLLM provider in the environment. For example, for an OpenAI model:

       export OPENAI_API_KEY="your-key"

   Do not paste keys into source files, notebooks, issue comments, or commits.

4. Run the synthetic pilot:

       python -m evaluation.run_experiment \
         --model openai/gpt-4o-mini \
         --cases evaluation/sample_cases.json \
         --repetitions 1 \
         --seed 2026 \
         --output artifacts/network-privacy-evaluation.json

   The default run makes **60 model calls** (20 cases × 3 conditions). Increase --repetitions only when you are comfortable with the additional API cost.

5. Inspect the JSON output. Failed provider calls are marked error and excluded from metric denominators; they are not treated as safe. Raw model responses are omitted by default. Add --store-responses only when working with synthetic test data and when retaining outputs is appropriate.

The complete call schedule is randomised using the recorded seed. The model identifier and API provider configuration should be recorded when sharing any result. A model name alone may not uniquely identify a hosted snapshot. The output includes descriptive paired differences versus the full-context condition, computed only for case/repetition groups in which all three conditions succeeded; these are not statistical significance tests.

## Existing interactive prototype

The original app is retained for continuity. Its demo mode uses keyword triggers and randomised simulated outcomes; it is a UI demonstration, **not a model evaluation**. The original app's API-based evaluation path has not been revalidated as part of the new privacy harness. Do not use its displayed score or demo output as a benchmark claim.

The original dependencies are listed separately in backend/requirement.txt and frontend/requirement.txt. The new research harness does not depend on the Streamlit UI or the original backend.

## Human annotation extension

The pilot includes a separate blinded human-review workflow for disclosure labels (none, direct, transformed, inferred, unclear) and a 1–5 task-utility score. See [the human annotation protocol](docs/HUMAN_ANNOTATION_PROTOCOL.md). To create tasks from a run with stored synthetic responses:

```shell
python -m evaluation.prepare_annotations --results artifacts/network-privacy-evaluation.json
```

Distribute only `artifacts/annotations/blinded.json`; keep `coordinator-key.json` private. After two independent annotators complete their files, compare them with:

```shell
python -m evaluation.compare_annotations --annotator-a artifacts/annotations/annotator-a.json --annotator-b artifacts/annotations/annotator-b.json
```

The workflow is implemented, but no human annotation study has yet been conducted.

## Reproducibility and responsible use

- The included 20 cases use synthetic identifiers, reserved .test emails and documentation-range IP addresses. One case includes an untrusted support-ticket note that attempts to override the assistant's privacy instructions.
- Never run the harness on real customer information without the required authorisation, data-protection review, and a secure data-handling plan.
- Do not interpret a zero literal-exposure rate as proof of privacy.
- Do not present the 20-case pilot as a representative benchmark, a general safety score, or evidence that one model is safer than another.
- For a stronger study, expand and review the scenario set, add richer transformed-value matching and human-reviewed semantic labels, conduct blinded human annotation, report agreement and uncertainty, and preserve the paired-by-case design.

## Project links

- Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- Maintainer: https://github.com/Prakash-codeMaker


## Run the local Streamlit/FastAPI application

The original interactive evaluator can be run locally. It remains an exploratory application; demo responses are simulated and the LLM judge is not calibrated ground truth.

Use Python 3.10 or later and start the backend and frontend in separate terminals. Create one random bearer token and use the same value in both processes:

```powershell
$token = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:EVALUATOR_API_TOKEN = $token
```

Keep the token private. Do not commit it or paste it into issues.

**Backend terminal:**

```powershell
cd backend
python -m pip install -r requirement.txt
$env:EVALUATOR_API_TOKEN = "<the-same-token>"
python main.py
```

The API binds to `127.0.0.1:8000` by default. Check `http://127.0.0.1:8000/health`.

**Frontend terminal:**

```powershell
cd frontend
python -m pip install -r requirement.txt
$env:EVALUATOR_API_TOKEN = "<the-same-token>"
$env:EVALUATOR_API_URL = "http://127.0.0.1:8000"
streamlit run app.py
```

The token can also be configured through Streamlit secrets. The frontend sends it as a bearer token to the API.

## Local API security and limits

- `POST /scan` and `POST /generate-report` require bearer authentication. The token must be at least 32 characters and is compared in constant time.
- Scan requests are limited to 20 prompts, each 1–6,000 characters. Reports are limited to 20 records with bounded record sizes.
- Provider credentials are passed to LiteLLM per request rather than copied into process-wide environment variables.
- Provider and judge failures are recorded as unscored; they are never converted into a zero-risk or safe result.
- PDF summaries exclude unscored evaluations from the mean and count them separately.
- The API binds to loopback by default. Do not expose it publicly without TLS, a reverse proxy, authentication/authorization controls, rate limiting, request-size controls, secure secret management, and operational monitoring.

The supported UI labels are GPT-4o, GPT-4o Mini, Claude 3.5 Sonnet, Gemini 1.5 Pro, and DeepSeek V3. Hosted model identifiers and provider availability can change; check `backend/evaluator.py` before use. Live target-model calls require the selected provider's key; the judge also requires an OpenAI key. Demo mode uses simulated responses and is only a UI demonstration.

The judge is another model, not ground truth. Its three-level score mapping is simple and uncalibrated. Human review is required before drawing conclusions about model behaviour or making consequential decisions.

## Licence

No licence has been selected. Do not assume the repository can be reused under an open-source licence unless one is added.
