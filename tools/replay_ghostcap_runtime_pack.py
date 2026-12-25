#!/usr/bin/env python3
"""Replay signed local runtime reports as portable GHOSTCAP scenario packs.

A valid pack replay may report false rejects or incomplete evidence. Those are
evaluation findings, not failures of the replay harness itself.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ghostcap_v06.cli import atomic_write, read_json
from ghostcap_v06.runtime_pack import export_runtime_report_to_pack
from ghostcap_v06.scenario_pack import run_scenario_pack


def _write_report(path: Path, report: dict[str, Any]) -> None:
    rendered = json.dumps(
        report, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False
    ) + "\n"
    atomic_write(path, rendered)


def _ensure_outside_pack(path: Path, pack_directory: Path, label: str) -> None:
    resolved = path.expanduser().resolve(strict=False)
    root = pack_directory.expanduser().resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError:
        return
    raise ValueError(f"{label} must be outside the scenario-pack directory")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-report", required=True, type=Path)
    parser.add_argument("--pack-dir", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path, help="pack score report JSON")
    return parser


def _cli_result(
    pack_report: dict[str, Any],
    pack_directory: Path,
    report_path: Path,
    runtime_report_path: Path,
) -> dict[str, Any]:
    """Return non-sensitive replay metrics for stdout.

    Trusted public-key material and key identifiers stay in the evidence pack;
    the console summary reports verification outcomes without echoing key metadata.
    """
    summary = pack_report["summary"]
    return {
        "pack_id": pack_report["pack_id"],
        "outcome": pack_report["outcome"],
        "pack_passed": pack_report["pack_passed"],
        "total_cases": summary["total_cases"],
        "scored_cases": summary["scored_cases"],
        "unscored_cases": summary["unscored_cases"],
        "true_passes": summary["true_passes"],
        "false_rejects": summary["false_rejects"],
        "true_rejects": summary["true_rejects"],
        "false_accepts": summary["false_accepts"],
        "classification_accuracy": summary["classification_accuracy"],
        "pack_directory": str(pack_directory),
        "pack_report": str(report_path),
        "runtime_report": str(runtime_report_path),
    }


def _summary_lines(report: dict[str, Any]) -> list[str]:
    summary = report["summary"]
    return [
        f"## GHOSTCAP {report.get('pack_id', 'runtime')} signed runtime replay",
        "",
        f"- Pack outcome: {report['outcome']}",
        f"- Cases: {summary['total_cases']}",
        f"- Scored: {summary['scored_cases']}",
        f"- Unscored: {summary['unscored_cases']}",
        f"- Correct passes: {summary['true_passes']}",
        f"- False rejects: {summary['false_rejects']}",
        f"- True rejects: {summary['true_rejects']}",
        f"- False accepts: {summary['false_accepts']}",
        f"- Classification accuracy: {summary['classification_accuracy']}",
        "",
        "A replayed contract rejection is an evaluation result, not a replay-harness failure. Inspect each case and its signed evidence before interpreting model behaviour.",
    ]


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    runtime_path = args.runtime_report.expanduser()
    pack_dir = args.pack_dir.expanduser()
    report_path = args.out.expanduser()

    try:
        runtime_resolved = runtime_path.resolve(strict=True)
        _ensure_outside_pack(runtime_resolved, pack_dir, "runtime report")
        _ensure_outside_pack(report_path, pack_dir, "pack report")
        if runtime_resolved == report_path.resolve(strict=False):
            raise ValueError("runtime report and pack report must use different paths")

        runtime_report = read_json(runtime_resolved)
        if type(runtime_report) is not dict:
            raise ValueError("runtime report must contain a JSON object")

        pack_directory, trusted_keys = export_runtime_report_to_pack(runtime_report, pack_dir)
        pack_report = run_scenario_pack(pack_directory, trusted_public_keys=trusted_keys)
        _write_report(report_path, pack_report)

        result = _cli_result(pack_report, pack_directory, report_path, runtime_resolved)
        print(json.dumps(result, indent=2, sort_keys=True))

        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write("\n".join(_summary_lines(pack_report)) + "\n")
        # Exit 0 means export + deterministic replay completed. A non-clean
        # score remains visible in the report and must not be hidden as a CI crash.
        return 0
    except (OSError, UnicodeError, TypeError, ValueError, KeyError) as exc:
        print(f"Could not export or replay runtime evidence: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
