"""Read-only snapshot of the public Telegraph evaluation-pool status.

This performs GET only. It never uploads rows, signs messages, or accesses a wallet.
Network failures are recorded as unavailable JSON so routine CI is not blocked.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

NODE = "https://devnode.telegraphprotocol.com"
INTENT_ID = "TASK_EXECUTION_QUALITY_GENERAL"


def fetch_status(timeout: float = 12.0) -> dict:
    query = urlencode({"intent_id": INTENT_ID})
    request = Request(
        f"{NODE}/api/evalpool/status?{query}",
        headers={"Accept": "application/json", "User-Agent": "GHOSTCAP-Mission10-preflight/1.0"},
        method="GET",
    )
    with urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("intent_id") != INTENT_ID:
        raise ValueError("node returned an unexpected eval-pool status payload")
    submitters = payload.get("submitters")
    eligible_submitters = payload.get("eligible_submitters")
    min_submitters = payload.get("min_submitters")
    for name, value in (
        ("submitters", submitters),
        ("eligible_submitters", eligible_submitters),
        ("min_submitters", min_submitters),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"node status field {name} is missing or invalid")
    return {
        "available": True,
        "intent_id": INTENT_ID,
        "node": NODE,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "submitters": submitters,
        "eligible_submitters": eligible_submitters,
        "min_submitters": min_submitters,
        "ready_for_use": eligible_submitters >= min_submitters,
        "counts": payload.get("counts", []),
        "by_state": payload.get("by_state", {}),
        "current_epoch": payload.get("current_epoch"),
        "snapshot": payload.get("snapshot"),
        "active_snapshot": payload.get("active_snapshot"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--strict", action="store_true", help="return non-zero if the public status cannot be fetched")
    args = parser.parse_args()
    try:
        report = fetch_status()
    except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
        report = {
            "available": False,
            "intent_id": INTENT_ID,
            "node": NODE,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "error": f"{type(exc).__name__}: {exc}",
        }
    rendered = json.dumps(report, indent=2, sort_keys=True)
    print(rendered)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 1 if args.strict and not report["available"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
