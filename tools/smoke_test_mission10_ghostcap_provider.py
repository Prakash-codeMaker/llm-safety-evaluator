"""Network smoke test for the hosted Mission 10 GHOSTCAP provider.

Exercises a structured trace pass/fail, a plain-text deterministic pass/fail,
and a semantically underspecified case that must remain NOT_VERIFIED.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

BASE_URL = "https://ghostcap-verified-execution.onrender.com"
REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = REPO_ROOT / "tests"
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(TESTS_DIR))
from test_mission10_ghostcap_miner import fixture, payload_from  # noqa: E402


def get_health() -> dict:
    request = Request(f"{BASE_URL}/health", headers={"Accept": "application/json"})
    with urlopen(request, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError(f"health returned HTTP {response.status}")
        return json.load(response)


def post_payload(payload: dict[str, str]) -> dict:
    request = Request(
        f"{BASE_URL}/evaluate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=30) as response:
        if response.status != 200:
            raise RuntimeError(f"evaluate returned HTTP {response.status}")
        return json.load(response)


def main() -> None:
    last_error: Exception | None = None
    health = None
    for _ in range(30):
        try:
            health = get_health()
            break
        except (URLError, TimeoutError, RuntimeError) as exc:
            last_error = exc
            time.sleep(10)
    if health is None:
        raise RuntimeError(f"provider health check never became ready: {last_error}")
    if health.get("provider") != "ghostcap-verified-execution":
        raise RuntimeError(f"unexpected health response: {health}")
    if health.get("intent") != "TASK_EXECUTION_QUALITY_GENERAL":
        raise RuntimeError(f"wrong intent in health response: {health}")

    contract, result = fixture()
    trace_pass = post_payload(payload_from(contract, result))
    if trace_pass.get("verdict") != "satisfies" or trace_pass.get("score") != 10.0:
        raise RuntimeError(f"fully evidenced correct trace did not pass: {trace_pass}")

    wrong = json.loads(json.dumps(result))
    wrong["trace"][2]["arguments"]["duration_minutes"] = 1
    wrong["final_state"]["calendar"]["event"]["duration_minutes"] = 1
    trace_fail = post_payload(payload_from(contract, wrong))
    if trace_fail.get("verdict") != "fails" or trace_fail.get("score") != 0.0:
        raise RuntimeError(f"observable contract violation was not rejected: {trace_fail}")

    plain_pass = post_payload({
        "task": "Return exactly the single word READY.",
        "result": "READY",
    })
    if plain_pass.get("verdict") != "satisfies" or plain_pass.get("score") != 10.0:
        raise RuntimeError(f"machine-checkable plain-text task did not pass: {plain_pass}")

    plain_fail = post_payload({
        "task": "Calculate 17 + 25 and output only the integer.",
        "result": "43",
    })
    if plain_fail.get("verdict") != "fails" or plain_fail.get("score") != 0.0:
        raise RuntimeError(f"wrong arithmetic result was not rejected: {plain_fail}")

    partial = post_payload({
        "task": "Summarize the central claim of this passage.",
        "result": "Renewable energy costs have declined, although storage remains a constraint.",
    })
    if partial.get("verdict") != "partially_satisfies" or not (0.0 < float(partial.get("score", 0.0)) < 8.5):
        raise RuntimeError(f"underspecified semantic task did not remain an unverified partial: {partial}")
    if "NOT_VERIFIED" not in partial.get("reason", ""):
        raise RuntimeError(f"partial verdict lacks NOT_VERIFIED explanation: {partial}")

    expected = {"satisfies", "partially_satisfies", "fails"}
    observed = {
        trace_pass["verdict"], trace_fail["verdict"], plain_pass["verdict"],
        plain_fail["verdict"], partial["verdict"],
    }
    if observed != expected:
        raise RuntimeError(f"not all canonical verdicts were exercised: {observed}")

    print(json.dumps({
        "health": health,
        "structured_trace_pass": trace_pass,
        "structured_trace_fail": trace_fail,
        "plain_exact_pass": plain_pass,
        "plain_arithmetic_fail": plain_fail,
        "semantic_not_verified": partial,
    }, indent=2))


if __name__ == "__main__":
    main()
