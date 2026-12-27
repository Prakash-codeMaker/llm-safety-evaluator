#!/usr/bin/env python3
"""Fail CI when a workflow references a mutable external GitHub Action ref."""

from __future__ import annotations

import re
import sys
from pathlib import Path

USES_LINE = re.compile(
    r"^(?P<indent>\s*)(?:-\s*)?uses:\s*(?P<ref>[^#\s]+)"
)
USES_BLOCK_SCALAR = re.compile(
    r"^(?P<indent>\s*)(?:-\s*)?uses:\s*[|>][+-]?\d?\s*(?:#.*)?$"
)
BLOCK_SCALAR = re.compile(
    r"^(?P<indent>\s*)(?:-\s*)?[^#][^:]*:\s*[|>][+-]?\d?\s*(?:#.*)?$"
)
ACTION_REF = re.compile(
    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*@(?P<sha>[0-9a-fA-F]{40})$"
)
DOCKER_DIGEST = re.compile(r"^docker://.+@sha256:[0-9a-fA-F]{64}$")


def check_workflow_text(text: str, source: str = "<memory>") -> tuple[int, list[str]]:
    """Return the external action count and human-readable pinning violations."""
    count = 0
    violations: list[str] = []
    block_scalar_indent: int | None = None

    for line_number, line in enumerate(text.splitlines(), start=1):
        current_indent = len(line) - len(line.lstrip())

        if block_scalar_indent is not None:
            if not line.strip() or current_indent > block_scalar_indent:
                continue
            block_scalar_indent = None

        uses_scalar = USES_BLOCK_SCALAR.match(line)
        if uses_scalar is not None:
            count += 1
            violations.append(
                f"{source}:{line_number}: block-scalar uses values are not allowed; "
                "write the action reference as a single scalar pinned to a full commit SHA"
            )
            block_scalar_indent = len(uses_scalar.group("indent"))
            continue

        scalar_match = BLOCK_SCALAR.match(line)
        if scalar_match is not None:
            block_scalar_indent = len(scalar_match.group("indent"))
            continue

        match = USES_LINE.match(line)
        if match is None:
            continue

        reference = match.group("ref")
        if len(reference) >= 2 and reference[0] == reference[-1] and reference[0] in {"'", '"'}:
            reference = reference[1:-1]

        if reference.startswith("./"):
            continue

        count += 1
        if ACTION_REF.fullmatch(reference) or DOCKER_DIGEST.fullmatch(reference):
            continue

        violations.append(
            f"{source}:{line_number}: mutable or unsupported action reference "
            f"{reference!r}; pin GitHub Actions to a full 40-character commit SHA "
            "or container actions to a sha256 digest"
        )

    return count, violations


def scan_workflows(workflow_dir: Path) -> tuple[int, int, list[str]]:
    if not workflow_dir.is_dir():
        raise FileNotFoundError(f"workflow directory does not exist: {workflow_dir}")

    files = sorted((*workflow_dir.rglob("*.yml"), *workflow_dir.rglob("*.yaml")))
    if not files:
        raise FileNotFoundError(f"no workflow YAML files found in: {workflow_dir}")

    action_count = 0
    violations: list[str] = []
    for path in files:
        count, file_violations = check_workflow_text(
            path.read_text(encoding="utf-8"), str(path)
        )
        action_count += count
        violations.extend(file_violations)

    return len(files), action_count, violations


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    workflow_dir = root / ".github" / "workflows"

    try:
        file_count, action_count, violations = scan_workflows(workflow_dir)
    except (OSError, UnicodeError) as exc:
        print(f"Workflow action pin check could not complete: {exc}", file=sys.stderr)
        return 2

    if violations:
        print("\n".join(violations), file=sys.stderr)
        print(
            f"FAILED: {len(violations)} unpinned reference(s) across "
            f"{file_count} workflow file(s).",
            file=sys.stderr,
        )
        return 1

    print(
        f"PASS: {action_count} external action reference(s) are immutably pinned "
        f"across {file_count} workflow file(s)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
