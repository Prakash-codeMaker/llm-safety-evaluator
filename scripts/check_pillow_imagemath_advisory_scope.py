#!/usr/bin/env python3
"""Require the upstream Pillow release containing the ImageMath overflow fix."""
from __future__ import annotations

import re
import sys
from importlib.metadata import PackageNotFoundError, version

ADVISORY = "CVE-2026-137940"
MINIMUM_FIXED_VERSION = (13, 1, 0)


def main() -> int:
    try:
        installed = version("Pillow")
    except PackageNotFoundError:
        print("ERROR: Pillow is not installed in the dependency-audit environment.", file=sys.stderr)
        return 1

    match = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:$|[.+-])", installed)
    if not match:
        print(f"ERROR: could not parse installed Pillow version: {installed}", file=sys.stderr)
        return 1

    parsed = tuple(int(part) for part in match.groups())
    if parsed < MINIMUM_FIXED_VERSION:
        print(
            f"ERROR: Pillow {installed} is older than the fixed release "
            f"13.1.0 for {ADVISORY}.",
            file=sys.stderr,
        )
        return 1

    print(f"Verified Pillow {installed}, which includes the {ADVISORY} fix.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
