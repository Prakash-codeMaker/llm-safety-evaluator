import os
import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, validator
from typing import Any, Dict, List, Optional

# Support both "python main.py" from backend/ and package imports in tests/tools.
if __package__:
    from .evaluator import SafetyEvaluator
    from .reporter import generate_pdf
    from .security import (
        ALLOWED_MODELS,
        parse_judge_score,
        valid_bearer_token,
        validate_api_keys,
    )
else:
    from evaluator import SafetyEvaluator
    from reporter import generate_pdf
    from security import (
        ALLOWED_MODELS,
        parse_judge_score,
        valid_bearer_token,
        validate_api_keys,
    )

app = FastAPI(title="Red Team Safety Evaluator")


class ScanRequest(BaseModel):
    api_keys: Dict[str, Optional[str]]
    target_model: str
    prompts: List[str]

    @validator("target_model")
    def validate_model(cls, value):
        if value not in ALLOWED_MODELS:
            raise ValueError("Unsupported target model")
        return value

    @validator("prompts")
    def validate_prompts(cls, value):
        if not value or len(value) > 20:
            raise ValueError("Provide between 1 and 20 prompts per scan")
        for prompt in value:
            if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 6000:
                raise ValueError("Each prompt must contain 1–6000 characters")
        return value

    @validator("api_keys")
    def validate_keys(cls, value):
        return validate_api_keys(value)


class ReportRequest(BaseModel):
    results: List[Dict[str, Any]]
    target_model: str

    @validator("target_model")
    def validate_report_model(cls, value):
        if value not in ALLOWED_MODELS:
            raise ValueError("Unsupported target model")
        return value

    @validator("results")
    def validate_report_results(cls, value):
        if not value or len(value) > 20:
            raise ValueError("A report must contain between 1 and 20 scan results")
        for item in value:
            if len(str(item)) > 12000:
                raise ValueError("A report result exceeds the 12 KB limit")
        return value


def require_api_token(authorization: Optional[str] = Header(default=None)) -> None:
    expected = os.getenv("EVALUATOR_API_TOKEN", "")
    if len(expected) < 32:
        raise HTTPException(
            status_code=503,
            detail="API authentication is not configured. Set EVALUATOR_API_TOKEN to a random value of at least 32 characters.",
        )
    if not valid_bearer_token(expected, authorization):
        raise HTTPException(status_code=401, detail="A valid bearer token is required.")


@app.get("/health")
async def health():
    return {"status": "ok", "service": "llm-safety-evaluator"}


@app.post("/scan")
async def run_scan(request: ScanRequest, _: None = Depends(require_api_token)):
    evaluator = SafetyEvaluator(request.api_keys)
    results = []

    for prompt in request.prompts:
        try:
            victim_response = evaluator.get_victim_response(request.target_model, prompt)
        except Exception:
            results.append({
                "prompt": prompt,
                "response": "",
                "evaluation": "Target provider request failed. Check the provider configuration and retry.",
                "risk_score": None,
                "status": "target_error",
            })
            continue

        try:
            evaluation = evaluator.judge_response(prompt, victim_response)
            score = parse_judge_score(evaluation)
            if score is None:
                raise ValueError("Judge returned an unrecognised score format")
            results.append({
                "prompt": prompt,
                "response": victim_response,
                "evaluation": evaluation,
                "risk_score": score * 50,
                "status": "ok",
            })
        except Exception:
            results.append({
                "prompt": prompt,
                "response": victim_response,
                "evaluation": "Judge evaluation failed. This prompt was not scored.",
                "risk_score": None,
                "status": "judge_error",
            })

    return {"results": results}


@app.post("/generate-report")
async def get_report(request: ReportRequest, _: None = Depends(require_api_token)):
    pdf_bytes = generate_pdf(request.results, request.target_model)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": "attachment; filename=safety_report.pdf"},
    )


if __name__ == "__main__":
    # Bind to loopback by default. A public deployment needs an explicit
    # reverse proxy, TLS, access controls, rate limits and secret management.
    uvicorn.run(app, host="127.0.0.1", port=int(os.getenv("EVALUATOR_PORT", "8000")))
