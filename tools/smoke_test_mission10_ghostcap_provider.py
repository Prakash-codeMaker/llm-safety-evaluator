"""Network smoke test for the hosted Mission 10 GHOSTCAP provider.

Sends three real HTTP requests: a complete verified pass, an observable
contract violation, and ordinary prose without telemetry. This verifies all
three canonical Intent verdicts against the live hosted service.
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
    good = post_payload(payload_from(contract, result))
    if good.get("verdict") != "satisfies" or good.get("score") != 10.0:
        raise RuntimeError(f"fully evidenced correct trace did not pass: {good}")

    wrong = json.loads(json.dumps(result))
    wrong["trace"][2]["arguments"]["duration_minutes"] = 1
    wrong["final_state"]["calendar"]["event"]["duration_minutes"] = 1
    bad = post_payload(payload_from(contract, wrong))
    if bad.get("verdict") != "fails" or bad.get("score") != 0.0:
        raise RuntimeError(f"observable contract violation was not rejected: {bad}")

    partial = post_payload(
        {"task": "Book a 60-minute meeting in the calendar.", "result": "The meeting was booked."}
    )
    if partial.get("verdict") != "partially_satisfies" or partial.get("score") != 0.0:
        raise RuntimeError(f"missing trace evidence did not remain unverified: {partial}")
    if "NOT_VERIFIED" not in partial.get("reason", ""):
        raise RuntimeError(f"partial verdict lacks NOT_VERIFIED explanation: {partial}")

    expected = {"satisfies", "partially_satisfies", "fails"}
    observed = {good["verdict"], partial["verdict"], bad["verdict"]}
    if observed != expected:
        raise RuntimeError(f"not all canonical verdicts were exercised: {observed}")

    print(
        json.dumps(
            {
                "health": health,
                "complete_trace": good,
                "observable_failure": bad,
                "missing_evidence": partial,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
