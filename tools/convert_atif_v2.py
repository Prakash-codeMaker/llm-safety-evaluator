#!/usr/bin/env python3
"""Convert one consolidated ATIF v2 trajectory into a GHOSTCAP trace bundle."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ghostcap_v06.atif_v2 import AtifConversionError, convert_atif_v2_trajectory


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--atif", required=True, type=Path, help="Consolidated ATIF v2 .atif.jsonl file")
    parser.add_argument("--trajectory-id", required=True, help="Exact trajectory_id to convert")
    parser.add_argument("--context-manifest", type=Path, help="Optional trusted context-evidence JSONL")
    parser.add_argument("--out", required=True, type=Path, help="Output GHOSTCAP trace bundle JSON")
    args = parser.parse_args(argv)

    try:
        bundle = convert_atif_v2_trajectory(
            args.atif,
            trajectory_id=args.trajectory_id,
            context_manifest=args.context_manifest,
        )
        payload = (json.dumps(bundle, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        _atomic_write(args.out, payload)
    except (AtifConversionError, OSError, ValueError) as exc:
        print(f"ghostcap ATIF conversion failed: {exc}", file=sys.stderr)
        return 2

    report = bundle["conversion_report"]
    print(json.dumps({
        "output": str(args.out),
        "trajectory_id": report["trajectory_id"],
        "tool_action_count": report["tool_action_count"],
        "visibility_proven_actions": report["visibility_proven_actions"],
        "warnings": report["warnings"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
