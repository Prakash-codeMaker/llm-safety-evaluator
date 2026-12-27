"""Validate the locally prepared Mission 10 TASK_EXECUTION_QUALITY eval-pool file.

The data is deliberately marked synthetic. Passing this validator checks format and
internal consistency only; it does not establish factual provenance or network admission.
"""
from __future__ import annotations

import argparse
import json
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

DEFAULT_DATASET = (
    Path(__file__).resolve().parents[1]
    / "telegraph" / "mission10" / "evalpool"
    / "task_execution_quality_general.synthetic.jsonl"
)
INTENT_ID = "TASK_EXECUTION_QUALITY_GENERAL"
EXPECTED_OUTPUT_KEYS = {"verdict", "reason", "score"}
ALLOWED_VERDICTS = {"satisfies", "partially_satisfies", "fails"}


def normalise_prompt(value: str) -> str:
    return " ".join(unicodedata.normalize("NFC", value).split())


def parse_output(value: str, row_number: int, field: str, errors: list[str]) -> None:
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        errors.append(f"row {row_number}: {field} is not valid JSON: {exc.msg}")
        return
    if not isinstance(parsed, dict):
        errors.append(f"row {row_number}: {field} must encode a JSON object")
        return
    if set(parsed) != EXPECTED_OUTPUT_KEYS:
        errors.append(f"row {row_number}: {field} must contain exactly verdict, reason and score")
        return
    if parsed.get("verdict") not in ALLOWED_VERDICTS:
        errors.append(f"row {row_number}: {field}.verdict is invalid")
    if not isinstance(parsed.get("reason"), str) or not parsed["reason"].strip():
        errors.append(f"row {row_number}: {field}.reason must be non-empty text")
    score = parsed.get("score")
    if isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 10:
        errors.append(f"row {row_number}: {field}.score must be a number from 0 to 10")


def validate_rows(rows: list[dict[str, Any]], min_rows: int = 20) -> list[str]:
    errors: list[str] = []
    if len(rows) < min_rows:
        errors.append(f"dataset must contain at least {min_rows} rows; found {len(rows)}")
    seen_prompts: set[str] = set()
    for row_number, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            errors.append(f"row {row_number}: row must be a JSON object")
            continue
        prompt = row.get("prompt")
        truth = row.get("truth")
        chosen = row.get("chosen")
        rejected = row.get("rejected")
        if not isinstance(prompt, str) or not 16 <= len(prompt) <= 16000:
            errors.append(f"row {row_number}: prompt must contain 16 to 16000 characters")
            prompt = ""
        if isinstance(prompt, str):
            normalised = normalise_prompt(prompt)
            if normalised in seen_prompts:
                errors.append(f"row {row_number}: duplicate normalised prompt")
            seen_prompts.add(normalised)
        for field, value in (("truth", truth), ("chosen", chosen), ("rejected", rejected)):
            if not isinstance(value, str) or not 8 <= len(value) <= 32000:
                errors.append(f"row {row_number}: {field} must contain 8 to 32000 characters")
        if row.get("intent_id") != INTENT_ID:
            errors.append(f"row {row_number}: intent_id must be {INTENT_ID}")
        if row.get("label_kind") != "preference_pair":
            errors.append(f"row {row_number}: label_kind must be preference_pair")
        provenance = row.get("provenance")
        if not isinstance(provenance, dict) or provenance.get("source_kind") != "synthetic":
            errors.append(f"row {row_number}: provenance.source_kind must disclose synthetic origin")
        if isinstance(chosen, str) and isinstance(rejected, str) and chosen == rejected:
            errors.append(f"row {row_number}: chosen and rejected must differ")
        if isinstance(truth, str) and isinstance(rejected, str) and truth == rejected:
            errors.append(f"row {row_number}: truth and rejected must differ")
        if isinstance(truth, str) and isinstance(chosen, str) and truth != chosen:
            errors.append(f"row {row_number}: chosen must match the authored reference answer")
        if isinstance(chosen, str):
            parse_output(chosen, row_number, "chosen", errors)
        if isinstance(rejected, str):
            parse_output(rejected, row_number, "rejected", errors)
    return errors


def load_rows(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                raise ValueError(f"blank JSONL line at {line_number}")
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"line {line_number} is not a JSON object")
            rows.append(value)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, default=DEFAULT_DATASET)
    args = parser.parse_args()
    rows = load_rows(args.file)
    errors = validate_rows(rows)
    if errors:
        print(json.dumps({"valid": False, "rows": len(rows), "errors": errors}, indent=2))
        return 1
    verdict_counts = Counter(json.loads(row["chosen"])["verdict"] for row in rows)
    print(json.dumps({
        "valid": True,
        "intent_id": INTENT_ID,
        "rows": len(rows),
        "verdict_counts": dict(sorted(verdict_counts.items())),
        "provenance": "synthetic; unverified until independently reviewed",
        "network_uploaded": False
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
