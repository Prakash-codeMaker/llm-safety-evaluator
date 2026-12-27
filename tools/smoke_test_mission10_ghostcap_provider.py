"""Network smoke test for the hosted Mission 10 GHOSTCAP provider.

This intentionally sends a plain-text pair. The correct answer is a
partially_satisfies / NOT_VERIFIED result, proving that the live endpoint
accepts the canonical task/result field names without inventing telemetry.
"""
from __future__ import annotations

import json
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

BASE_URL = "https://ghostcap-verified-execution.onrender.com"


def get_health() -> dict:
    request = Request(f"{BASE_URL}/health", headers={"Accept": "application/json"})
    with urlopen(request, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError(f"health returned HTTP {response.status}")
        return json.load(response)


def post_plain_text() -> dict:
    payload = json.dumps(
        {
            "task": "Book a 60-minute meeting in the calendar.",
            "result": "The meeting was booked.",
        }
    ).encode("utf-8")
    request = Request(
        f"{BASE_URL}/evaluate",
        data=payload,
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
    for attempt in range(30):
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

    answer = post_plain_text()
    if set(answer) != {"verdict", "reason", "score"}:
        raise RuntimeError(f"unexpected Intent response fields: {answer}")
    if answer["verdict"] != "partially_satisfies":
        raise RuntimeError(f"plain text must not pass without trace evidence: {answer}")
    if "NOT_VERIFIED" not in answer["reason"] or answer["score"] != 0:
        raise RuntimeError(f"missing-evidence response was not fail-closed: {answer}")
    print(json.dumps({"health": health, "plain_text_evaluation": answer}, indent=2))


if __name__ == "__main__":
    main()
