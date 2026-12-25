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
MAX_JSON_NESTING_DEPTH = 100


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


def _has_excessive_json_nesting(raw: bytes, *, max_depth: int = MAX_JSON_NESTING_DEPTH) -> bool:
    """Bound JSON container nesting before parsing, consistently across Python versions."""
    depth = 0
    in_string = False
    escaped = False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == ord("\\\\"):
                escaped = True
            elif byte == ord('"'):
                in_string = False
            continue
        if byte == ord('"'):
            in_string = True
        elif byte in (ord("{"), ord("[")):
            depth += 1
            if depth > max_depth:
                return True
        elif byte in (ord("}"), ord("]")) and depth:
            depth -= 1
    return False


def read_json(path: Path) -> Any:
    """Read bounded, strict UTF-8 JSON and reject duplicate keys and excessive nesting."""
    # Read at most one byte beyond the limit. This also avoids a stat/read race
    # where a file grows after its size was checked.
    with path.open("rb") as handle:
        raw = handle.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError(f"{path}: exceeds the {MAX_INPUT_BYTES}-byte input limit")
    if _has_excessive_json_nesting(raw):
        raise ValueError(
            f"{path}: exceeds the maximum JSON container nesting depth of "
            f"{MAX_JSON_NESTING_DEPTH}"
        )
    text = raw.decode("utf-8")
    return json.loads(
        text,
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
    parser.add_argument("--expected-trace-sha256", help="SHA-256 digest retrieved from a separately trusted trace store")
    parser.add_argument("--trace-signature", type=Path, help="detached Ed25519 trace-signature envelope JSON")
    parser.add_argument(
        "--trusted-public-key", action="append", default=[], metavar="KEY_ID=PEM_PATH",
        help="trusted Ed25519 public key; may be repeated for key rotation",
    )
    parser.add_argument(
        "--expected-run-id",
        help="run ID retrieved from the trusted run context; required for signature verification",
    )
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
        signature = read_json(args.trace_signature) if args.trace_signature is not None else None
        trusted_public_keys: dict[str, bytes] = {}
        public_key_paths: list[Path] = []
        for specification in args.trusted_public_key:
            if "=" not in specification:
                raise ValueError("--trusted-public-key must use KEY_ID=PEM_PATH")
            key_id, raw_path = specification.split("=", 1)
            if not key_id or not raw_path or key_id in trusted_public_keys:
                raise ValueError("--trusted-public-key has an empty or duplicate key ID/path")
            public_path = Path(raw_path)
            if public_path.stat().st_size > 64 * 1024:
                raise ValueError(f"{public_path}: public key exceeds 64 KiB")
            trusted_public_keys[key_id] = public_path.read_bytes()
            public_key_paths.append(public_path)

        input_paths = [args.contract, args.trace, args.initial_state, args.final_state]
        if args.trace_signature is not None:
            input_paths.append(args.trace_signature)
        input_paths.extend(public_key_paths)
        if args.out is not None:
            output_resolved = args.out.resolve()
            if any(output_resolved == source.resolve() for source in input_paths):
                raise ValueError("--out must not overwrite an input file")
        report = evaluate(
            contract, trace, initial_state, final_state,
            expected_trace_sha256=args.expected_trace_sha256,
            trace_signature=signature,
            trusted_public_keys=trusted_public_keys if args.trusted_public_key else None,
            expected_run_id=args.expected_run_id,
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
