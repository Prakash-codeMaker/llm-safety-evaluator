"""Read-only snapshot of live Telegraph intent/miner and EVAL-pool coverage.

Only GET requests are made. The output is inventory evidence for choosing an
existing canonical contribution target; it does not submit, sign, or spend.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

NODE = "https://devnode.telegraphprotocol.com"
CANDIDATE_INTENTS = (
    "TASK_EXECUTION_QUALITY_GENERAL",
    "LLM_OUTPUT_EVALUATION_GENERAL",
    "CODE_REVIEW_GENERAL",
    "SECURITY_REVIEW_GENERAL",
    "VULNERABILITY_TRIAGE_GENERAL",
    "CODE_PATCH_VERIFY_GENERAL",
    "REGRESSION_VERIFY_GENERAL",
    "CODE_GENERATION_GENERAL",
    "WEB_SEARCH_GENERAL",
    "QUESTION_ANSWERING_GENERAL",
    "FACT_CHECK_GENERAL",
)


def get_json(url: str, timeout: float = 12.0):
    request = Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "GHOSTCAP-Mission10-inventory/1.0"},
        method="GET",
    )
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def inventory() -> dict:
    stamp = datetime.now(timezone.utc).isoformat()
    intents_payload = get_json(f"{NODE}/engine/v1/intents")
    catalog = intents_payload.get("intents") if isinstance(intents_payload, dict) else None
    if not isinstance(catalog, list):
        raise ValueError("intent catalog response has no intents array")
    by_name = {}
    for item in catalog:
        if not isinstance(item, dict):
            continue
        name = item.get("intent_name")
        if isinstance(name, str):
            by_name[name] = item

    results = []
    for name in CANDIDATE_INTENTS:
        item = by_name.get(name)
        if item is None:
            results.append({"intent_id": name, "canonical": False, "status_available": False})
            continue
        row = {
            "intent_id": name,
            "canonical": bool(item.get("canonical", True)),
            "class": item.get("class"),
            "miner_count": item.get("miner_count"),
            "description": item.get("description"),
            "status_available": False,
        }
        if not row["canonical"]:
            results.append(row)
            continue
        try:
            detail = get_json(f"{NODE}/engine/v1/intents/{quote(name, safe='')}")
            if isinstance(detail, dict) and detail.get("intent_name") == name:
                request = detail.get("request") if isinstance(detail.get("request"), dict) else {}
                response = detail.get("response") if isinstance(detail.get("response"), dict) else {}
                row["detail_available"] = True
                row["request_params"] = request.get("params", [])
                row["response_fields"] = response.get("fields", [])
                row["response_format_available"] = bool(response.get("fields"))
                row["lifecycle"] = detail.get("lifecycle")
                onchain = detail.get("onchain") if isinstance(detail.get("onchain"), dict) else {}
                row["onchain_ready"] = onchain.get("ready")
            else:
                row["detail_available"] = False
                row["detail_error"] = "intent detail response did not match the requested canonical name"
        except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            row["detail_available"] = False
            row["detail_error"] = f"{type(exc).__name__}: {exc}"

        query = urlencode({"intent_id": name})
        try:
            status = get_json(f"{NODE}/api/evalpool/status?{query}")
            if isinstance(status, dict) and status.get("intent_id") == name:
                for key in (
                    "submitters",
                    "eligible_submitters",
                    "min_submitters",
                    "ready_for_use",
                    "by_state",
                    "counts",
                    "current_epoch",
                    "active_snapshot",
                    "snapshot",
                ):
                    if key in status:
                        row[key] = status[key]
                row["status_available"] = True
        except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            row["status_error"] = f"{type(exc).__name__}: {exc}"
        results.append(row)

    ordered = sorted(
        results,
        key=lambda x: (
            not x.get("canonical", False),
            x.get("miner_count") if isinstance(x.get("miner_count"), int) else 10**9,
            x.get("eligible_submitters") if isinstance(x.get("eligible_submitters"), int) else 10**9,
            x.get("by_state", {}).get("eligible", 10**9) if isinstance(x.get("by_state"), dict) else 10**9,
            x["intent_id"],
        ),
    )
    return {
        "available": True,
        "node": NODE,
        "fetched_at": stamp,
        "method": "GET only",
        "candidate_intents": len(CANDIDATE_INTENTS),
        "canonical_candidates_found": sum(1 for x in results if x.get("canonical")),
        "inventory_sorted_by_lowest_miner_count_then_pool_size": ordered,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = inventory()
    except (HTTPError, URLError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
        report = {
            "available": False,
            "node": NODE,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "method": "GET only",
            "error": f"{type(exc).__name__}: {exc}",
        }
    rendered = json.dumps(report, indent=2, sort_keys=True)
    print(rendered)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
