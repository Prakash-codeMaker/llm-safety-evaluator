#!/usr/bin/env python3
"""Run the public, unlabelled WitnessBench synthetic pilot reproducibly."""
from __future__ import annotations
import argparse, hashlib, json, platform, subprocess, sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def run_step(name: str, command: list[str]) -> None:
    print("\n" + "=" * 72, flush=True)
    print(name, flush=True)
    print("$ " + " ".join(command), flush=True)
    print("=" * 72, flush=True)
    result = subprocess.run(command, cwd=ROOT, check=False)
    if result.returncode:
        raise SystemExit(f"FAILED: {name} (exit code {result.returncode})")

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "artifacts" / "witnessbench_v0_1")
    args = parser.parse_args()
    out = args.output_dir if args.output_dir.is_absolute() else ROOT / args.output_dir
    out.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    cases = HERE / "cases.json"
    predictions, interventions = out / "predictions.json", out / "interventions.json"
    commands = [
        ("1/5 — Validate public case structure (no labels)", [py, str(HERE / "validate_public_cases.py")]),
        ("2/5 — Run deterministic metamorphic tests", [py, "-m", "unittest", "discover", "-s", str(HERE / "tests"), "-p", "test_*.py", "-v"]),
        ("3/5 — Run evaluator self-tests", [py, str(HERE / "run_witnessbench.py"), "--self-test", "--cases", str(cases)]),
        ("4/5 — Evaluate all verifier-visible cases", [py, str(HERE / "run_witnessbench.py"), "--cases", str(cases), "--out", str(predictions)]),
        ("5/5 — Run deterministic fault interventions", [py, str(HERE / "simulate_witness_faults.py"), "--cases", str(cases), "--out", str(interventions)]),
    ]
    for name, command in commands:
        run_step(name, command)
    prediction_doc = json.loads(predictions.read_text(encoding="utf-8"))
    intervention_doc = json.loads(interventions.read_text(encoding="utf-8"))
    rows = prediction_doc.get("predictions", [])
    if len(rows) != 60:
        raise SystemExit(f"FAILED: expected 60 predictions, found {len(rows)}")
    tracked = [
        HERE / "cases.json", HERE / "run_witnessbench.py", HERE / "simulate_witness_faults.py",
        HERE / "validate_public_cases.py", HERE / "tests" / "test_witnessbench.py", HERE / "run_all.py",
    ]
    outputs = [predictions, interventions]
    manifest = {
        "protocol": "ghostcap-witnessbench-public-run-manifest-v1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "python_version": sys.version,
        "platform": platform.platform(),
        "commands": [[str(part) for part in command] for _, command in commands],
        "inputs": {str(p.relative_to(ROOT)): {"sha256": sha256(p), "bytes": p.stat().st_size} for p in tracked},
        "outputs": {p.name: {"sha256": sha256(p), "bytes": p.stat().st_size} for p in outputs},
        "case_count": len(rows),
        "fault_intervention_count": intervention_doc.get("variant_count", 0),
        "label_handling": {
            "public_release": "verifier-visible cases only; no case labels are included",
            "evaluator": "does not read labels",
            "fault_simulator": "does not read labels",
            "performance_scoring": "not performed",
        },
        "status": "completed_synthetic_execution_not_independent_validation",
        "limitations": [
            "Authored synthetic fixtures, not live agent episodes.",
            "No independent human adjudication has been completed.",
            "Source authority and independence groups are fixture declarations.",
            "The runner does not cryptographically verify signatures.",
            "No fair competitor baseline or production-provider experiment is included.",
        ],
    }
    (out / "run_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("\nWITNESSBENCH SYNTHETIC PILOT EXECUTION COMPLETED")
    print(f"Cases evaluated: {len(rows)}")
    print(f"Fault interventions: {intervention_doc.get('variant_count', 0)}")
    print("No hidden labels were included or scored.")
    print("Execution is not independent scientific validation.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
