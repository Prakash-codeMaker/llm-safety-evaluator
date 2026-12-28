"""Command-line interface for the GHOSTCAP v0.6 scorer."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

from . import SCHEMA_VERSION, evaluate

PACKAGE_VERSION = "0.6.0a1"
MAX_INPUT_BYTES = 25 * 1024 * 1024


class DuplicateJSONKeyError(ValueError):
    """Raised when an input JSON object repeats a key."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise DuplicateJSONKeyError(f"duplicate JSON object key: {key}")
        value[key] = item
    return value


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")


def read_json(path: Path) -> Any:
    """Read bounded, strict UTF-8 JSON and reject duplicate object keys."""
    size = path.stat().st_size
    if size > MAX_INPUT_BYTES:
        raise ValueError(f"{path}: exceeds the {MAX_INPUT_BYTES}-byte input limit")
    raw = path.read_text(encoding="utf-8")
    return json.loads(
        raw,
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )


def atomic_write(path: Path, content: str) -> None:
    """Write a report through a private temporary file and atomic rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghostcap",
        description="Score an instrumented tool-use trace against a GHOSTCAP task contract.",
    )
    parser.add_argument("--version", action="version", version=f"ghostcap {PACKAGE_VERSION} (schema {SCHEMA_VERSION})")
    parser.add_argument("--contract", required=True, type=Path, help="versioned task contract JSON")
    parser.add_argument("--trace", required=True, type=Path, help="instrumented tool-call/result trace JSON")
    parser.add_argument("--initial-state", required=True, type=Path, help="pre-run state snapshot JSON")
    parser.add_argument("--final-state", required=True, type=Path, help="post-run state snapshot JSON")
    parser.add_argument("--out", type=Path, help="atomically write the full JSON report to this path")
    parser.add_argument("--quiet", action="store_true", help="do not print the score report or summary to stdout")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        contract = read_json(args.contract)
        trace = read_json(args.trace)
        initial_state = read_json(args.initial_state)
        final_state = read_json(args.final_state)
        input_paths = [args.contract, args.trace, args.initial_state, args.final_state]
        if args.out is not None:
            output_resolved = args.out.resolve()
            if any(output_resolved == source.resolve() for source in input_paths):
                raise ValueError("--out must not overwrite an input file")
        # The verifier secret is configured out-of-band, never stored in the trace.
        # A 64-character hexadecimal value represents a 32-byte HMAC key.
        attestation_key = os.environ.get("GHOSTCAP_EFFECT_ATTESTATION_KEY")
        report = evaluate(
            contract,
            trace,
            initial_state,
            final_state,
            effect_attestation_key=attestation_key,
        )
        rendered = json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
        if args.out is not None:
            atomic_write(args.out, rendered)
    except (OSError, UnicodeError, json.JSONDecodeError, DuplicateJSONKeyError, ValueError, TypeError) as exc:
        print(f"ghostcap: {exc}", file=sys.stderr)
        return 2

    if not args.quiet:
        if args.out is None:
            print(rendered, end="")
        else:
            print(json.dumps({
                "schema_version": SCHEMA_VERSION,
                "task_id": report.get("task_id"),
                "strict_success": report.get("strict_success"),
                "report_path": str(args.out),
            }, ensure_ascii=False))
    return 0 if report["strict_success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
