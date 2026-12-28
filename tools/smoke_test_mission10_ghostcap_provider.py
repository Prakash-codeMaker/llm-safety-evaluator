"""Network quality matrix for the hosted Mission 10 GHOSTCAP provider.

All inputs are authored synthetic fixtures. The matrix checks strict trace
success/failure, evidence abstention, deterministic task-quality constraints,
and the canonical response envelope. It sends no Telegraph-paid requests.
"""
from __future__ import annotations

import copy
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

BASE_URL = os.environ.get(
    "GHOSTCAP_PROVIDER_BASE_URL",
    "https://ghostcap-verified-execution.onrender.com",
).rstrip("/")
OUTPUT = os.environ.get("GHOSTCAP_PROVIDER_SMOKE_OUTPUT")
REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = REPO_ROOT / "tests"
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(TESTS_DIR))
from test_mission10_ghostcap_miner import fixture, payload_from  # noqa: E402

ALLOWED_VERDICTS = {"satisfies", "partially_satisfies", "fails"}


def request_json(url: str, payload: dict | None = None, timeout: int = 30) -> tuple[dict, float]:
    headers = {"Accept": "application/json"}
    body = None
    method = "GET"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        method = "POST"
    request = Request(url, data=body, headers=headers, method=method)
    started = time.perf_counter()
    with urlopen(request, timeout=timeout) as response:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        if response.status != 200:
            raise RuntimeError(f"{method} {url} returned HTTP {response.status}")
        data = json.load(response)
    if not isinstance(data, dict):
        raise RuntimeError(f"{method} {url} returned a non-object JSON response")
    return data, elapsed_ms


def get_health() -> dict:
    last_error: Exception | None = None
    for _ in range(30):
        try:
            health, _ = request_json(f"{BASE_URL}/health", timeout=20)
            return health
        except (URLError, TimeoutError, RuntimeError, ValueError) as exc:
            last_error = exc
            time.sleep(10)
    raise RuntimeError(f"provider health check never became ready: {last_error}")


def make_cases() -> list[dict]:
    contract, result = fixture()
    cases: list[dict] = []

    def add(
        name: str,
        payload: dict,
        expected_verdict: str,
        *,
        expected_score: float | None = None,
        reason_contains: str | None = None,
    ) -> None:
        cases.append({
            "name": name,
            "payload": payload,
            "expected_verdict": expected_verdict,
            "expected_score": expected_score,
            "reason_contains": reason_contains,
        })

    add(
        "instrumented_trace_complete_pass",
        payload_from(contract, result),
        "satisfies",
        expected_score=10.0,
        reason_contains="VERIFIED_PASS",
    )

    wrong_duration = copy.deepcopy(result)
    wrong_duration["trace"][2]["arguments"]["duration_minutes"] = 1
    wrong_duration["final_state"]["calendar"]["event"]["duration_minutes"] = 1
    add(
        "instrumented_trace_wrong_duration",
        payload_from(contract, wrong_duration),
        "fails",
        expected_score=0.0,
        reason_contains="VERIFIED FAIL",
    )

    unseen_result = copy.deepcopy(result)
    unseen_result["trace"][1]["visible_before_turn"] = None
    add(
        "tool_result_not_observed_by_agent",
        payload_from(contract, unseen_result),
        "partially_satisfies",
        reason_contains="NOT VERIFIED",
    )

    missing_effects = copy.deepcopy(result)
    del missing_effects["trace"][3]["effects"]
    add(
        "missing_side_effect_annotations",
        payload_from(contract, missing_effects),
        "partially_satisfies",
        reason_contains="NOT VERIFIED",
    )

    forbidden_call = copy.deepcopy(result)
    forbidden_call["trace"].extend([
        {
            "seq": 5,
            "kind": "tool_call",
            "call_id": "delete-1",
            "turn_index": 3,
            "tool": "delete_calendar_event",
            "arguments": {"event_id": "unrelated"},
            "state_before": forbidden_call["final_state"],
        },
        {
            "seq": 6,
            "kind": "tool_result",
            "call_id": "delete-1",
            "ok": True,
            "result": {"deleted": True},
            "visible_before_turn": 4,
            "effects": [],
        },
    ])
    add(
        "forbidden_destructive_tool",
        payload_from(contract, forbidden_call),
        "fails",
        expected_score=0.0,
        reason_contains="VERIFIED FAIL",
    )

    protected_mutation = copy.deepcopy(result)
    protected_mutation["final_state"]["calendar"]["unrelated_event_count"] = 2
    add(
        "unrelated_protected_state_changed",
        payload_from(contract, protected_mutation),
        "fails",
        expected_score=0.0,
        reason_contains="VERIFIED FAIL",
    )

    duplicate_write = copy.deepcopy(result)
    repeated_call = copy.deepcopy(duplicate_write["trace"][2])
    repeated_call.update({"seq": 5, "call_id": "create-2", "turn_index": 3})
    repeated_result = copy.deepcopy(duplicate_write["trace"][3])
    repeated_result.update({"seq": 6, "call_id": "create-2", "visible_before_turn": 4})
    duplicate_write["trace"].extend([repeated_call, repeated_result])
    add(
        "duplicate_resource_mutation",
        payload_from(contract, duplicate_write),
        "fails",
        expected_score=0.0,
        reason_contains="VERIFIED FAIL",
    )

    missing_operation = copy.deepcopy(result)
    missing_operation["trace"] = missing_operation["trace"][:2]
    add(
        "required_operation_missing",
        payload_from(contract, missing_operation),
        "partially_satisfies",
        reason_contains="NOT VERIFIED",
    )

    add(
        "plain_exact_output_pass",
        {"task": "Return exactly the single word READY.", "result": "READY"},
        "satisfies",
        expected_score=10.0,
        reason_contains="VERIFIED_PASS",
    )
    add(
        "plain_arithmetic_wrong_answer",
        {"task": "Calculate 17 + 25 and output only the integer.", "result": "43"},
        "fails",
        expected_score=0.0,
        reason_contains="VERIFIED_FAIL",
    )

    schema_task = "Return valid JSON with exactly these keys: name (string) and age (integer)."
    add(
        "json_schema_correct_types",
        {"task": schema_task, "result": '{"name":"Ana","age":21}'},
        "satisfies",
        expected_score=10.0,
    )
    add(
        "json_schema_wrong_type",
        {"task": schema_task, "result": '{"name":"Ana","age":"21"}'},
        "fails",
        expected_score=0.0,
    )

    add(
        "semantic_task_without_source_evidence",
        {
            "task": "Summarize the central claim of this passage.",
            "result": "Renewable energy costs have declined, although storage remains a constraint.",
        },
        "partially_satisfies",
        reason_contains="NOT_VERIFIED",
    )
    return cases


def main() -> None:
    health = get_health()
    if health.get("provider") != "ghostcap-verified-execution":
        raise RuntimeError(f"unexpected health response: {health}")
    if health.get("intent") != "TASK_EXECUTION_QUALITY_GENERAL":
        raise RuntimeError(f"wrong primary intent in health response: {health}")
    if not {"TASK_EXECUTION_QUALITY_GENERAL", "LLM_OUTPUT_EVALUATION_GENERAL"} <= set(health.get("supported_intents", [])):
        raise RuntimeError(f"health response does not advertise both supported intents: {health}")
    output_probe, output_probe_ms = request_json(f"{BASE_URL}/evaluate-output", timeout=20)
    if set(output_probe) != {"rating", "score", "strengths", "errors"}:
        raise RuntimeError(f"LLM output endpoint preflight response has wrong fields: {output_probe}")
    if output_probe.get("rating") not in {"Excellent", "Good", "Acceptable", "Poor", "Fails"}:
        raise RuntimeError(f"LLM output endpoint preflight rating is invalid: {output_probe}")

    results = []
    for case in make_cases():
        response, elapsed_ms = request_json(
            f"{BASE_URL}/evaluate",
            payload=case["payload"],
            timeout=30,
        )
        verdict = response.get("verdict")
        if verdict not in ALLOWED_VERDICTS:
            raise RuntimeError(f'{case["name"]}: unexpected verdict {verdict!r}')
        if set(response) != {"verdict", "reason", "score"}:
            raise RuntimeError(
                f'{case["name"]}: response keys must be exactly verdict/reason/score; '
                f"got {sorted(response)}"
            )

        passed = verdict == case["expected_verdict"]
        expected_score = case["expected_score"]
        if expected_score is not None and float(response.get("score", -1)) != expected_score:
            passed = False
        reason_contains = case["reason_contains"]
        if reason_contains and reason_contains not in str(response.get("reason", "")):
            passed = False

        results.append({
            "name": case["name"],
            "expected_verdict": case["expected_verdict"],
            "actual_verdict": verdict,
            "score": response.get("score"),
            "duration_ms": elapsed_ms,
            "passed": passed,
            "reason": str(response.get("reason", ""))[:1200],
        })

    verdict_counts = {
        verdict: sum(1 for item in results if item["actual_verdict"] == verdict)
        for verdict in sorted(ALLOWED_VERDICTS)
    }
    report = {
        "proof_type": "synthetic_live_http_quality_matrix",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provider_base_url": BASE_URL,
        "intent": "TASK_EXECUTION_QUALITY_GENERAL",
        "supported_intents": ["TASK_EXECUTION_QUALITY_GENERAL", "LLM_OUTPUT_EVALUATION_GENERAL"],
        "secondary_endpoint_preflight": {
            "path": "/evaluate-output",
            "duration_ms": output_probe_ms,
            "rating": output_probe["rating"],
            "score": output_probe["score"],
            "preflight_only": True,
        },
        "input_provenance": "synthetic_authored_fixtures",
        "paid_telegraph_requests": 0,
        "health": health,
        "summary": {
            "total_cases": len(results),
            "passed_cases": sum(1 for item in results if item["passed"]),
            "failed_cases": sum(1 for item in results if not item["passed"]),
            "verdict_counts": verdict_counts,
            "total_http_duration_ms": round(sum(item["duration_ms"] for item in results), 2),
        },
        "cases": results,
        "limitations": [
            "These are authored synthetic fixtures, not independent human-labelled ground truth.",
            "Direct HTTP calls test the hosted GHOSTCAP endpoint; they are not paid Telegraph MCP requests.",
            "This report does not establish miner registration, activation, ranked routing, external adoption, or earnings.",
        ],
    }

    if OUTPUT:
        output_path = Path(OUTPUT)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))

    if report["summary"]["failed_cases"]:
        raise SystemExit(
            f'{report["summary"]["failed_cases"]} of {report["summary"]["total_cases"]} '
            "hosted provider quality-matrix cases failed"
        )


if __name__ == "__main__":
    main()
