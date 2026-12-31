#!/usr/bin/env python3
"""Guard the time-boxed Pillow ImageMath advisory exception.

Pillow 13.0.0 is the newest published PyPI release at the time this exception
was added. The upstream fix is merged but not yet included in a release.
This guard permits only that exact version until 2027-01-20 and rejects
first-party or installed third-party Python code that imports/calls the
affected ImageMath interface. Remove the pip-audit ignore as soon as a fixed
Pillow release is available; do not extend the date without a fresh review.
"""
from __future__ import annotations

import ast
import sys
import sysconfig
from datetime import date
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

ADVISORY = "CVE-2026-137940"
APPROVED_PILLOW_VERSION = "13.0.0"
EXPIRES_ON = date(2027, 1, 20)
REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIRS = ("backend", "evaluation", "frontend", "ghostcap_v06", "tests", "tools")
FORBIDDEN_MODULES = {
    "ImageMath",
    "PIL.ImageMath",
    "PIL._imagingmath",
    "_imagingmath",
}
FORBIDDEN_NAMES = {"lambda_eval", "unsafe_eval", "_imagingmath"}


def dotted_name(node: ast.AST) -> str | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return ".".join(reversed(parts))
    return None


def inspect_python_source(path: Path) -> list[str]:
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, UnicodeError, SyntaxError) as exc:
        return [f"{path}: could not inspect Python source ({exc})"]

    findings: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in FORBIDDEN_MODULES:
                    findings.append(f"{path}:{node.lineno}: import of {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module in {"PIL", "PIL.ImageMath", "PIL._imagingmath"}:
                for alias in node.names:
                    if (
                        module in {"PIL.ImageMath", "PIL._imagingmath"}
                        or (module == "PIL" and alias.name in {"ImageMath", "_imagingmath"})
                    ):
                        findings.append(
                            f"{path}:{node.lineno}: import of {module}.{alias.name}"
                        )
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            findings.append(f"{path}:{node.lineno}: reference to {node.id}")
        elif isinstance(node, ast.Attribute):
            name = dotted_name(node)
            if name and (
                name.startswith("PIL.ImageMath.")
                or name.startswith("PIL._imagingmath.")
                or node.attr in {"lambda_eval", "unsafe_eval"}
            ):
                findings.append(f"{path}:{node.lineno}: reference to {name}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if any(token in value for token in ("PIL.ImageMath", "PIL._imagingmath")):
                findings.append(f"{path}:{node.lineno}: dynamic reference to a forbidden Pillow module")
    return findings


def python_files(root: Path):
    if not root.exists():
        return
    for path in root.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".pyi"}:
            yield path


def main() -> int:
    today = date.today()
    if today >= EXPIRES_ON:
        print(
            f"ERROR: {ADVISORY} exception expired on {EXPIRES_ON}; "
            "remove the pip-audit ignore or reassess against a newly published Pillow release.",
            file=sys.stderr,
        )
        return 1

    try:
        installed_version = version("Pillow")
    except PackageNotFoundError:
        print("ERROR: Pillow is not installed in the dependency-audit environment.", file=sys.stderr)
        return 1
    if installed_version != APPROVED_PILLOW_VERSION:
        print(
            f"ERROR: expected Pillow {APPROVED_PILLOW_VERSION} for the temporary exception; "
            f"found {installed_version}. Reassess and remove the exception if this is a fixed release.",
            file=sys.stderr,
        )
        return 1

    findings: list[str] = []
    checker_path = Path(__file__).resolve()
    for directory in SOURCE_DIRS:
        for path in python_files(REPO_ROOT / directory):
            if path.resolve() != checker_path:
                findings.extend(inspect_python_source(path))

    # Inspect installed Python dependencies too, excluding Pillow's own
    # ImageMath implementation (the vulnerable module itself).
    for package_root in {Path(sysconfig.get_paths()[key]) for key in ("purelib", "platlib") if key in sysconfig.get_paths()}:
        if not package_root.exists():
            continue
        for path in python_files(package_root):
            try:
                relative = path.relative_to(package_root).as_posix()
            except ValueError:
                continue
            if relative == "PIL/ImageMath.py":
                continue
            findings.extend(inspect_python_source(path))

    if findings:
        print(f"ERROR: {ADVISORY} exception scope check failed:", file=sys.stderr)
        for finding in sorted(set(findings)):
            print(f"  - {finding}", file=sys.stderr)
        return 1

    print(
        f"Scoped exception accepted: Pillow {installed_version}; "
        f"{ADVISORY} expires {EXPIRES_ON}; no affected ImageMath imports/calls "
        "found in first-party code or installed Python dependencies."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
