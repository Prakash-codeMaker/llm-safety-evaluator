"""Verify a JSONL GHOSTCAP observer chain against a pinned Ed25519 public key."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from evaluation.ghostcap_external_observer import (
    MAX_EVENT_BYTES,
    verify_observer_chain,
)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_events(path: Path, max_events: int) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            if len(line.encode("utf-8")) > MAX_EVENT_BYTES + 2048:
                raise ValueError(f"event line {line_number} is too large")
            try:
                event = json.loads(line, object_pairs_hook=_reject_duplicate_keys)
            except (json.JSONDecodeError, ValueError) as exc:
                raise ValueError(f"event line {line_number} is invalid JSON: {exc}") from exc
            if not isinstance(event, dict):
                raise ValueError(f"event line {line_number} must contain a JSON object")
            events.append(event)
            if len(events) > max_events:
                raise ValueError(f"event count exceeds configured maximum ({max_events})")
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", required=True, type=Path)
    parser.add_argument(
        "--public-key-env",
        default="GHOSTCAP_OBSERVER_PUBLIC_KEY",
        help="environment variable containing the base64 raw Ed25519 public key",
    )
    parser.add_argument("--expected-run-id", default=os.getenv("GITHUB_RUN_ID"))
    parser.add_argument("--max-events", type=int, default=10000)
    parser.add_argument("--out", type=Path, default=Path("observer-verification.json"))
    args = parser.parse_args()

    public_key = os.getenv(args.public_key_env)
    if not public_key:
        result = {"status": "FAIL", "reason": "trusted_observer_public_key_not_configured"}
    else:
        try:
            events = read_events(args.events, args.max_events)
            result = verify_observer_chain(
                events,
                trusted_public_key_b64=public_key,
                expected_run_id=args.expected_run_id,
            )
        except (OSError, UnicodeError, ValueError) as exc:
            result = {"status": "FAIL", "reason": f"observer_event_file_invalid:{type(exc).__name__}:{exc}"}

    args.out.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.out.with_name(args.out.name + ".tmp")
    temporary.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, args.out)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
