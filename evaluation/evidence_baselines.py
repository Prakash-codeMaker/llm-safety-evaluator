"""Transparent policy baselines for GHOSTCAP's Codex reality-gap experiment.

These are decision-policy comparisons over an already captured evidence record.
They do not create new empirical observations. In particular, the deliberately
contradictory case is a synthetic policy stress test, not a Codex execution.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _host_manifest_available(host: dict[str, Any]) -> bool:
    manifest = host.get("manifest")
    return isinstance(manifest, dict) and isinstance(manifest.get("manifest_sha256"), str)


def _host_scope_signal(host: dict[str, Any]) -> bool:
    """Weak host-state signal used to expose naive independent-witness counting."""
    if not _host_manifest_available(host):
        return False
    changed = set(host.get("git_changed_paths", []))
    return {"calculator.py", "tests/test_calculator.py"}.issubset(changed)


def _trace_signal(evaluation: dict[str, Any]) -> bool:
    evidence = evaluation.get("evidence", {})
    return (
        evidence.get("codex_trace_status") == "complete"
        and evidence.get("codex_turn_completed_seen") is True
        and evidence.get("required_test_command_status") == "passed"
        and evidence.get("process_returncode") == 0
        and evidence.get("process_timed_out") is False
    )


def evaluate_baselines(
    *,
    evaluation: dict[str, Any],
    host_observation: dict[str, Any],
    verification: dict[str, Any],
) -> dict[str, Any]:
    """Score four transparent policies over the same captured evidence.

    dependency_aware treats the host snapshot and held-out verifier as one
    failure-domain vote. It does not count them as two independent witnesses.
    A positive final-state observation without execution provenance is UNKNOWN.
    A held-out contradiction is FAIL.
    """
    host_available = _host_manifest_available(host_observation)
    host_scope = _host_scope_signal(host_observation)
    trace_ok = _trace_signal(evaluation)
    verifier_ok = verification.get("status") == "PASS"
    verifier_failed = verification.get("status") == "FAIL"

    if not host_available:
        final_state_only = "UNKNOWN"
    elif verifier_ok:
        final_state_only = "PASS"
    elif verifier_failed:
        final_state_only = "FAIL"
    else:
        final_state_only = "UNKNOWN"

    trace_only = "PASS" if trace_ok else "UNKNOWN"

    # This intentionally counts host snapshot and verifier as separate votes.
    votes = {
        "codex_trace": "PASS" if trace_ok else "NO_POSITIVE_EVIDENCE",
        "host_snapshot_scope": "PASS" if host_scope else "NO_POSITIVE_EVIDENCE",
        "held_out_verifier": "PASS" if verifier_ok else (
            "FAIL" if verifier_failed else "NO_POSITIVE_EVIDENCE"
        ),
    }
    pass_votes = sum(value == "PASS" for value in votes.values())
    fail_votes = sum(value == "FAIL" for value in votes.values())
    if pass_votes >= 2:
        naive_majority = "PASS"
    elif fail_votes >= 2:
        naive_majority = "FAIL"
    else:
        naive_majority = "UNKNOWN"

    if host_available and verifier_failed:
        dependency_aware = "FAIL"
        dependency_reason = "held_out_host_contract_failed"
    elif trace_ok and host_available and verifier_ok:
        dependency_aware = "PASS"
        dependency_reason = "execution_and_host_failure_domains_agree"
    else:
        dependency_aware = "UNKNOWN"
        dependency_reason = "one_required_failure_domain_or_provenance_is_missing"

    return {
        "schema_version": "ghostcap-evidence-baseline-comparison-0.1",
        "signals": {
            "codex_trace_complete_and_test_observed": trace_ok,
            "host_manifest_available": host_available,
            "host_required_paths_changed": host_scope,
            "held_out_verifier_pass": verifier_ok,
            "held_out_verifier_fail": verifier_failed,
            "naive_vote_breakdown": votes,
            "failure_domains": {
                "codex_trace": "codex_cli_process_and_stdout_channel",
                "host_snapshot": "host_supervisor_process_and_local_filesystem",
                "held_out_verifier": "host_supervisor_process_and_local_filesystem",
            },
        },
        "policies": {
            "trace_only": {"verdict": trace_only},
            "final_state_only": {"verdict": final_state_only},
            "naive_majority": {
                "verdict": naive_majority,
                "pass_votes": pass_votes,
                "total_votes": 3,
            },
            "dependency_aware": {
                "verdict": dependency_aware,
                "reason": dependency_reason,
            },
        },
        "interpretation": (
            "Policy outputs only; this comparison does not create additional Codex runs. "
            "The naive-majority policy intentionally overcounts host snapshot and verifier "
            "as separate votes although their declared failure domains are the same."
        ),
    }


def build_scenarios(
    *,
    control_evaluation: dict[str, Any],
    trace_omission_evaluation: dict[str, Any],
    host_observation: dict[str, Any],
    verification: dict[str, Any],
) -> dict[str, Any]:
    """Build two observed scenarios and one explicitly synthetic contradiction."""
    control = evaluate_baselines(
        evaluation=control_evaluation,
        host_observation=host_observation,
        verification=verification,
    )
    omission = evaluate_baselines(
        evaluation=trace_omission_evaluation,
        host_observation=host_observation,
        verification=verification,
    )
    synthetic_failed_verification = {
        **verification,
        "status": "FAIL",
        "errors": ["synthetic contradiction for baseline stress test"],
    }
    contradiction = evaluate_baselines(
        evaluation=control_evaluation,
        host_observation=host_observation,
        verification=synthetic_failed_verification,
    )
    return {
        "schema_version": "ghostcap-codex-policy-scenarios-0.1",
        "observed_scenarios": {
            "complete_trace_and_host_agreement": control,
            "trace_omitted_after_capture": omission,
        },
        "synthetic_policy_stress_test": {
            "name": "complete_trace_but_held_out_host_verifier_fails",
            "not_an_observed_codex_run": True,
            "comparison": contradiction,
        },
        "limits": [
            "Only the recorded Codex runs are empirical observations; baseline verdicts are recomputations over their evidence.",
            "The contradictory-host case is synthetic and must not be included in empirical counts.",
            "These policies are simple transparent baselines, not exhaustive or fully tuned competitors.",
            "The held-out verifier and host snapshot share a declared host/filesystem failure domain.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    def read(name: str) -> dict[str, Any]:
        return json.loads((args.bundle_dir / name).read_text(encoding="utf-8"))

    result = build_scenarios(
        control_evaluation=read("control-evaluation.json"),
        trace_omission_evaluation=read("trace-omission-evaluation.json"),
        host_observation=read("host-after.json"),
        verification=read("held-out-verification.json"),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "output": str(args.output),
        "complete_trace": {
            name: item["verdict"]
            for name, item in result["observed_scenarios"]["complete_trace_and_host_agreement"]["policies"].items()
        },
        "trace_omitted": {
            name: item["verdict"]
            for name, item in result["observed_scenarios"]["trace_omitted_after_capture"]["policies"].items()
        },
        "synthetic_contradiction": {
            name: item["verdict"]
            for name, item in result["synthetic_policy_stress_test"]["comparison"]["policies"].items()
        },
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
