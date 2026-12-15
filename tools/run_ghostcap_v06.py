#!/usr/bin/env python3
"""Backward-compatible repository-local entry point for the GHOSTCAP CLI."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghostcap_v06.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
