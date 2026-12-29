#!/usr/bin/env python3
"""Conservative dependency-aware provenance audit; never assigns task verdicts."""
from __future__ import annotations
import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

TRACE = {"trace_events", "trace_summary", "result_metrics", "trace_report"}
SIM = "business_simulator_evidence"
CHANNELS = {
    "workspace_diff": "workspace_capture",
    "container_lifecycle": "container_lifecycle",
    "execution_probe_evidence": "execution_probe",
    "security_probe_evidence": "security_probe",
    "provider_request_evidence.events": "provider_request_log",
}
NON_WITNESS = {
    "verifier_score", "judge_combined_score", "verifier_stdout", "verifier_stderr",
    "score_markdown", "scoring_inputs_manifest", "verifier_gate", "runner_policy",
    "container_archive_manifest",
}


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"line {number} is not an object")
            rows.append(value)
    return rows


def roots(name: str, items: dict[str, dict[str, Any]], seen: set[str] | None = None) -> set[str]:
    seen = set() if seen is None else seen
    if name in seen:
        raise ValueError(f"dependency cycle at {name}")
    seen.add(name)
    record = items.get(name)
    parents = (record or {}).get("derived_from", []) or []
    if not parents:
        return {name}
    found = set()
    for parent in parents:
        if not isinstance(parent, str) or not parent:
            raise ValueError(f"invalid parent for {name}: {parent!r}")
        found.update(roots(parent, items, seen.copy()))
    return found


def analyze_run(row: dict[str, Any]) -> dict[str, Any]:
    items = {}
    for artifact in row.get("source_artifacts", []) or []:
        if not isinstance(artifact, dict) or not isinstance(artifact.get("artifact"), str):
            raise ValueError("malformed source artifact")
        name = artifact["artifact"]
        if name in items:
            raise ValueError(f"duplicate artifact {name}")
        items[name] = artifact

    names = [
        name for name in items
        if name not in NON_WITNESS
        and (name in TRACE or name in CHANNELS or name == SIM or name.startswith(SIM + "."))
    ]
    files = [name for name in names if items[name].get("path") and items[name].get("sha256")]
    trace_names = sorted(set(names) & TRACE)
    trace_roots = sorted({root for name in trace_names for root in roots(name, items)})
    simulator_files = sorted(
        name for name in names
        if name.startswith(SIM + ".") and items[name].get("path") and items[name].get("sha256")
    )

    families = {}
    if trace_names:
        families["trace_collector_lineage"] = {
            "artifacts": trace_names, "roots": trace_roots, "independence": "not_established"
        }
    if simulator_files:
        families["business_simulator_trust_domain"] = {
            "artifacts": simulator_files, "independence": "not_independent_within_family"
        }
    for name, family in CHANNELS.items():
        item = items.get(name)
        if item and item.get("path") and item.get("sha256"):
            families[family] = {
                "artifacts": [name],
                "producer": item.get("producer"),
                "independence": item.get("independence", "not_established"),
            }

    identity = row.get("identity") or {}
    return {
        "identity": {key: identity.get(key) for key in ("task_id", "model", "harness")},
        "naive_candidate_files": len(files),
        "candidate_files": files,
        "trace_artifacts": trace_names,
        "trace_roots": trace_roots,
        "simulator_artifacts": simulator_files,
        "families": families,
        "verified_independent_families": [
            name for name, value in families.items()
            if value.get("independence") == "independently_verified"
        ],
        "unresolved_independence_families": [
            name for name, value in families.items()
            if value.get("independence") == "not_established"
        ],
        "historical_scores_used": False,
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    runs = [analyze_run(row) for row in rows]
    by_harness = defaultdict(list)
    by_task = defaultdict(list)
    for run in runs:
        by_harness[run["identity"].get("harness") or "unknown"].append(run)
        by_task[run["identity"].get("task_id") or "unknown"].append(run)

    def breakdown(groups):
        result = {}
        for name, values in sorted(groups.items()):
            result[name] = {
                "runs": len(values),
                "naive_candidate_files": sum(item["naive_candidate_files"] for item in values),
                "dependency_aware_families": sum(len(item["families"]) for item in values),
                "simulator_bundle_runs": sum(bool(item["simulator_artifacts"]) for item in values),
            }
        return result

    naive = sum(run["naive_candidate_files"] for run in runs)
    family_count = sum(len(run["families"]) for run in runs)
    return {
        "schema_version": "ghostcap_dependency_audit_v0_1",
        "status": "descriptive_provenance_audit_not_verdict_comparison",
        "run_count": len(runs),
        "unique_task_count": len(by_task),
        "unique_harness_count": len(by_harness),
        "naive_candidate_file_count": naive,
        "dependency_aware_family_count": family_count,
        "file_count_reduction_after_documented_grouping": naive - family_count,
        "file_count_reduction_fraction": round((naive - family_count) / naive, 6) if naive else 0,
        "trace_chain": {
            "runs": sum(bool(run["trace_artifacts"]) for run in runs),
            "artifact_records": sum(len(run["trace_artifacts"]) for run in runs),
            "explicit_roots": sum(len(run["trace_roots"]) for run in runs),
        },
        "simulator_bundle": {
            "runs": sum(bool(run["simulator_artifacts"]) for run in runs),
            "file_artifacts": sum(len(run["simulator_artifacts"]) for run in runs),
        },
        "verified_independent_families": sum(len(run["verified_independent_families"]) for run in runs),
        "by_harness": breakdown(by_harness),
        "by_task": breakdown(by_task),
        "runs": runs,
        "limitations": [
            "Derived artifacts and documented same-producer simulator files are grouped; other unlinked sources remain unresolved, not independent.",
            "Different files or producers do not prove independent failure domains.",
            "Historical verifier/Judge scores are excluded; no labels or verdicts are inferred.",
            "No accuracy, false-PASS, false-FAIL, UNKNOWN, or superiority metrics are produced.",
            "Independent human adjudication is still required.",
        ],
    }


def write_review_template(manifests: list[Path], output: Path, moderator_key: Path | None = None) -> None:
    cases = []
    for manifest_path in manifests:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        alias = manifest.get("sample_model_alias") or manifest_path.parent.name
        cases.extend((alias, case) for case in manifest.get("cases", []))
    cases.sort(key=lambda pair: (
        pair[1].get("identity", {}).get("task_id", ""),
        pair[1].get("identity", {}).get("harness", ""),
        pair[0],
    ))
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "blind_case_id", "reviewer_id", "action_result_completeness", "source_authority",
            "run_actor_target_binding", "freshness_and_coverage", "source_dependency_groups",
            "evidence_supported_verdict", "rationale_and_evidence_paths", "confidence_1_to_5",
            "disagreement_notes",
        ])
        for index, _ in enumerate(cases, 1):
            writer.writerow([f"B{index:03d}"] + [""] * 10)

    if moderator_key:
        moderator_key.parent.mkdir(parents=True, exist_ok=True)
        with moderator_key.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["blind_case_id", "sample_case_id", "task_id", "model_alias", "harness"])
            for index, (alias, case) in enumerate(cases, 1):
                identity = case.get("identity", {})
                writer.writerow([
                    f"B{index:03d}", case.get("case_id", ""), identity.get("task_id", ""),
                    alias, identity.get("harness", ""),
                ])


def markdown(report: dict[str, Any]) -> str:
    lines = [
        "# GHOSTCAP dependency-aware source-lineage audit",
        "",
        "**Status:** descriptive provenance audit; not a task-verdict or performance comparison.",
        "",
        f"- Runs: **{report['run_count']}** across **{report['unique_task_count']} tasks** and **{report['unique_harness_count']} harnesses**.",
        f"- Naive file-level candidate count: **{report['naive_candidate_file_count']}**.",
        f"- Documented dependency-aware source-family count: **{report['dependency_aware_family_count']}**.",
        f"- File-count reduction from known grouping: **{report['file_count_reduction_after_documented_grouping']} ({report['file_count_reduction_fraction']:.1%})**; this is a count correction, not an accuracy gain.",
        f"- Independently verified source families: **{report['verified_independent_families']}**.",
        "",
        f"Trace lineage: {report['trace_chain']['artifact_records']} artifact metadata records collapse to {report['trace_chain']['explicit_roots']} explicit roots across {report['trace_chain']['runs']} runs. Trace summaries, derived metrics and the trace report are not new action witnesses.",
        "",
        f"Simulator lineage: {report['simulator_bundle']['file_artifacts']} file artifacts across {report['simulator_bundle']['runs']} runs are grouped into one same-producer simulator trust domain per run.",
        "",
        "## By harness", "",
        "| Harness | Runs | Naive files | Dependency-aware families | Simulator bundle runs |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, value in report["by_harness"].items():
        lines.append(
            f"| {name} | {value['runs']} | {value['naive_candidate_files']} | "
            f"{value['dependency_aware_families']} | {value['simulator_bundle_runs']} |"
        )
    lines += [
        "", "## By task", "",
        "| Task | Runs | Naive files | Dependency-aware families | Simulator bundle runs |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, value in report["by_task"].items():
        lines.append(
            f"| {name} | {value['runs']} | {value['naive_candidate_files']} | "
            f"{value['dependency_aware_families']} | {value['simulator_bundle_runs']} |"
        )
    lines += [
        "", "## Interpretation", "",
        "1. File-level counting overstates corroboration where artifacts share an explicit derivation chain or documented producer trust domain.",
        "2. The remaining candidate channels are not declared independent. Unlinked files stay unresolved.",
        "3. Historical scores are not ground truth. No GHOSTCAP task labels or comparative accuracy are produced.",
        "4. The 80-case reviewer template is masked from model/harness metadata and historical scores, but trace content may reveal harness; it is therefore score/model-masked, not perfectly blind.",
        "5. Two reviewers must label independently; a third reviewer adjudicates disagreements before predictions are unblinded.",
        "",
        "Reproduce with: python benchmarks/tracetrial_posthoc/dependency_audit.py --lineage-inventory PATH --output-dir OUT.",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lineage-inventory", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--review-manifest", type=Path, action="append", default=[])
    parser.add_argument("--moderator-key", type=Path)
    args = parser.parse_args()

    report = summarize(read_jsonl(args.lineage_inventory))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "dependency_audit.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    (args.output_dir / "dependency_audit.md").write_text(markdown(report), encoding="utf-8")
    with (args.output_dir / "per_run_dependency_audit.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "task_id", "model", "harness", "naive_candidate_files", "dependency_aware_families",
            "trace_artifacts", "trace_roots", "simulator_artifacts",
        ])
        for run in report["runs"]:
            identity = run["identity"]
            writer.writerow([
                identity["task_id"], identity["model"], identity["harness"],
                run["naive_candidate_files"], len(run["families"]), len(run["trace_artifacts"]),
                len(run["trace_roots"]), len(run["simulator_artifacts"]),
            ])
    if args.review_manifest:
        write_review_template(
            args.review_manifest,
            args.output_dir / "blind_review_template_80.csv",
            args.moderator_key,
        )
    print(json.dumps({key: value for key, value in report.items() if key != "runs"}, indent=2))


if __name__ == "__main__":
    main()
