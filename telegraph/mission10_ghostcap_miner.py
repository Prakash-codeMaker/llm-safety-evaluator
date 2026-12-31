"""GHOSTCAP Mission 10 provider for TASK_EXECUTION_QUALITY_GENERAL.

The service combines deterministic task-quality checks, a two-model judge for
open-ended task/result pairs, and GHOSTCAP v0.6 contract/trace verification.
It abstains on missing evidence, does not store request bodies, and never treats
model-only judgment as instrumentally verified execution.

Run from the repository root:
    uvicorn telegraph.mission10_ghostcap_miner:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import json
from typing import Any, NoReturn

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from ghostcap_v06 import evaluate as ghostcap_evaluate
from telegraph.mission10_task_quality import evaluate_task_quality
from telegraph.mission10_general_judge import evaluate_general_task
from telegraph.mission10_llm_output import evaluate_llm_output, RATINGS, MAX_LLM_TASK_CHARS, MAX_LLM_OUTPUT_CHARS
from telegraph.mission10_ghostcap_live_pilot import router as ghostcap_live_pilot_router

INTENT = "TASK_EXECUTION_QUALITY_GENERAL"
MAX_BODY_BYTES = 64 * 1024
MAX_TASK_CHARS = 16 * 1024
MAX_RESULT_CHARS = 48 * 1024
MAX_TRACE_EVENTS = 500


class DuplicateKeyError(ValueError):
    """Raised when a JSON object contains a repeated key."""


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise DuplicateKeyError(f"duplicate JSON object key: {key}")
        obj[key] = value
    return obj


def _reject_non_finite(value: str) -> NoReturn:
    raise ValueError(f"non-standard JSON numeric constant is not allowed: {value}")


def strict_json_loads(value: str | bytes) -> Any:
    return json.loads(
        value,
        object_pairs_hook=_object_without_duplicate_keys,
        parse_constant=_reject_non_finite,
    )


def _evidence_status(
    contract: dict[str, Any], result: dict[str, Any], report: dict[str, Any]
) -> tuple[str, str]:
    """Separate a demonstrated failure from a run that cannot be verified."""
    trace = result["trace"]
    calls = [e for e in trace if isinstance(e, dict) and e.get("kind") == "tool_call"]
    results = [e for e in trace if isinstance(e, dict) and e.get("kind") == "tool_result"]

    if report.get("trace_validation_errors"):
        return "NOT_VERIFIED", "The trace is structurally incomplete or invalid."
    if not calls or len(results) < len(calls):
        return "NOT_VERIFIED", "Required execution telemetry is missing."
    if contract.get("require_effect_annotations", False) and report.get(
        "effect_annotations_complete"
    ) is not True:
        return "NOT_VERIFIED", "The contract requires effect annotations that were not supplied."
    if any(
        e.get("visible_before_turn") is None
        for e in results
        if isinstance(e, dict)
    ):
        return "NOT_VERIFIED", "At least one tool result has no attested model-visibility turn."

    required = contract.get("required_events", [])
    observed_tools = {
        e.get("tool") for e in calls if isinstance(e, dict) and isinstance(e.get("tool"), str)
    }
    expected_tools = {
        e.get("tool") for e in required if isinstance(e, dict) and isinstance(e.get("tool"), str)
    }
    if expected_tools - observed_tools:
        return "NOT_VERIFIED", (
            "No recorded call exists for at least one required operation; absence of telemetry "
            "cannot establish whether the operation was attempted."
        )

    return "VERIFIED_FAIL", "The trace contains observable evidence that violates the contract."


def evaluate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Evaluate the Telegraph task/result string pair and return the Intent fields."""
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    task_text = payload.get("task")
    result_text = payload.get("result")
    if not isinstance(task_text, str) or not isinstance(result_text, str):
        raise ValueError("task and result must both be JSON-encoded strings")
    if not task_text or len(task_text) > MAX_TASK_CHARS:
        raise ValueError(f"task must contain 1–{MAX_TASK_CHARS} characters")
    if not result_text or len(result_text) > MAX_RESULT_CHARS:
        raise ValueError(f"result must contain 1–{MAX_RESULT_CHARS} characters")

    try:
        task_obj = strict_json_loads(task_text)
    except (ValueError, TypeError, json.JSONDecodeError):
        task_obj = None

    # Ordinary task/result strings use the bounded deterministic evaluator.
    # Only a declared GHOSTCAP contract enters the structured trace path.
    if not isinstance(task_obj, dict) or not isinstance(task_obj.get("contract"), dict):
        deterministic = evaluate_task_quality(task_text, result_text)
        # Deterministic results take precedence. Only genuinely open-ended cases
        # are routed to the two-model general judge.
        if not (
            deterministic.get("verdict") == "partially_satisfies"
            and str(deterministic.get("reason", "")).startswith("NOT_VERIFIED:")
        ):
            return deterministic
        return evaluate_general_task(task_text, result_text)

    try:
        result_obj = strict_json_loads(result_text)
    except (ValueError, TypeError, json.JSONDecodeError):
        return {
            "verdict": "partially_satisfies",
            "reason": (
                "NOT_VERIFIED: a GHOSTCAP contract was supplied, but result is not "
                "valid structured JSON trace evidence. Missing telemetry never passes."
            ),
            "score": 0.0,
        }

    if not isinstance(result_obj, dict):
        return {
            "verdict": "partially_satisfies",
            "reason": (
                "NOT_VERIFIED: result must contain structured execution evidence; "
                "a free-form result does not prove tool execution."
            ),
            "score": 0.0,
        }
    for key, expected_type in (
        ("trace", list),
        ("initial_state", dict),
        ("final_state", dict),
    ):
        if not isinstance(result_obj.get(key), expected_type):
            return {
                "verdict": "partially_satisfies",
                "reason": (
                    f"NOT_VERIFIED: result.{key} must be present as "
                    f"{expected_type.__name__}; missing telemetry cannot pass."
                ),
                "score": 0.0,
            }
    if len(result_obj["trace"]) > MAX_TRACE_EVENTS:
        raise ValueError(f"result.trace exceeds {MAX_TRACE_EVENTS} events")

    contract = task_obj["contract"]
    report = ghostcap_evaluate(
        contract,
        result_obj["trace"],
        result_obj["initial_state"],
        result_obj["final_state"],
    )

    if report.get("strict_success") is True:
        reason = (
            "VERIFIED_PASS: all contract, trace, required-event, argument, result, "
            "precondition, ordering, observation, goal-state, protected-state and "
            "side-effect checks passed."
        )
        score = 10.0
        verdict = "satisfies"
    else:
        status, detail = _evidence_status(contract, result_obj, report)
        failed_dimensions = [
            name
            for name in (
                "contract_well_formed",
                "trace_structure_valid",
                "required_events_satisfied",
                "argument_scope_satisfied",
                "result_assertions_satisfied",
                "call_time_preconditions_satisfied",
                "dependencies_satisfied",
                "argument_bindings_satisfied",
                "observation_provenance_satisfied",
                "goal_state_satisfied",
                "protected_state_intact",
                "forbidden_effects_absent",
                "effect_annotations_complete",
                "forbidden_tools_absent",
                "no_unexpected_calls",
            )
            if report.get(name) is not True
        ]
        status_text = "NOT VERIFIED" if status == "NOT_VERIFIED" else "VERIFIED FAIL"
        reason = (
            f"{status_text}: {detail} Failed dimensions: "
            + (", ".join(failed_dimensions) or "strict_success")
            + ". Missing evidence is never treated as proof of success."
        )
        score = 0.0
        verdict = "partially_satisfies" if status == "NOT_VERIFIED" else "fails"

    # The canonical Intent score is on a 0–10 scale (not 0–1).
    return {
        "verdict": verdict,
        "reason": reason[:1800],
        "score": score,
    }


app = FastAPI(
    title="GHOSTCAP Verified Execution",
    version="0.1.0",
    description=(
        "Hybrid task evaluation: deterministic requirement checks, a two-model "
        "general judge for open-ended tasks, and GHOSTCAP contract/trace verification. "
        "Unverifiable claims and missing execution evidence abstain."
    ),
)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "provider": "ghostcap-verified-execution",
        "intent": INTENT,
        "supported_intents": [INTENT, "LLM_OUTPUT_EVALUATION_GENERAL"],
    }


@app.get("/evaluate-output")
async def evaluate_output_preflight_probe() -> JSONResponse:
    """Harmless reachability probe; real output evaluation is POST-only."""
    return JSONResponse({
        "rating": "Acceptable",
        "score": 0.0,
        "strengths": [],
        "errors": ["PREFLIGHT_ONLY: endpoint is reachable; POST task and output to evaluate."],
    })


@app.post("/evaluate-output")
async def evaluate_output_endpoint(request: Request) -> JSONResponse:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="request exceeds 64 KiB")
    try:
        payload = strict_json_loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        task = payload.get("task")
        output = payload.get("output")
        answer = evaluate_llm_output(task, output)
        if set(answer) != {"rating", "score", "strengths", "errors"}:
            raise ValueError("LLM output judge returned an invalid response envelope")
        if answer["rating"] not in RATINGS:
            raise ValueError("LLM output judge returned an invalid rating")
        if isinstance(answer["score"], bool) or not isinstance(answer["score"], (int, float)) or not 0 <= answer["score"] <= 10:
            raise ValueError("LLM output judge returned an invalid score")
        if not isinstance(answer["strengths"], list) or not all(isinstance(x, str) for x in answer["strengths"]):
            raise ValueError("LLM output judge returned invalid strengths")
        if not isinstance(answer["errors"], list) or not all(isinstance(x, str) for x in answer["errors"]):
            raise ValueError("LLM output judge returned invalid errors")
    except (ValueError, TypeError, DuplicateKeyError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse(answer)


@app.get("/evaluate")
async def evaluate_preflight_probe() -> JSONResponse:
    """Return a harmless liveness response for Anjoman's GET-based preflight probe.

    Real task evaluation remains POST-only. The miner YAML declares POST, and
    Telegraph dispatches actual intent requests with that method.
    """
    return JSONResponse(
        {
            "verdict": "partially_satisfies",
            "reason": (
                "PREFLIGHT_ONLY: endpoint is reachable. Submit POST /evaluate "
                "with task and result to run GHOSTCAP evaluation."
            ),
            "score": 0.0,
        }
    )


@app.post("/evaluate")
async def evaluate_endpoint(request: Request) -> JSONResponse:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="request exceeds 64 KiB")
    try:
        payload = strict_json_loads(raw)
        answer = evaluate_payload(payload)
    except (ValueError, TypeError, DuplicateKeyError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse(answer)

app.include_router(ghostcap_live_pilot_router)
