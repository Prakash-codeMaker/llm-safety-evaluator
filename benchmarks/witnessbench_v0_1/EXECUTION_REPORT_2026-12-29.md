# GHOSTCAP-WitnessBench v0.1 — execution report

**Date:** 2026-12-29  
**Status:** successful synthetic execution; not independent scientific validation  
**Public review:** https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/130  
**Commit:** `c4e22c22babba6b16d660ee6bd4e18b610a6bff5`  
**Workflow run:** https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52527927201

## What executed

The public, unlabelled pilot completed on:

| Runtime | Cases | Fault interventions | Outcome |
|---|---:|---:|---|
| Python 3.10.22 | 60 | 80 | Success |
| Python 3.11.18 | 60 | 80 | Success |
| Python 3.12.16 | 60 | 80 | Success |

Each run:
1. Validated the public case structure without reading labels.
2. Ran the 19 deterministic metamorphic/regression tests.
3. Ran the native GHOSTCAP trace-contract self-test.
4. Evaluated all 60 verifier-visible cases.
5. Ran 80 deterministic evidence fault interventions.
6. Uploaded predictions, interventions, and a SHA-256 run manifest.

The native GHOSTCAP trace-contract adapter returned `strict_success=true` for all 60 fixture traces. Idempotent retries are represented as attempts for one logical obligation; both calls remain in the trace, and the evidence layer separately checks for duplicate durable commits.

## Cross-version comparison

The Python 3.10, 3.11, and 3.12 artifacts were downloaded and compared. These decision-bearing outputs were identical across all three environments:

- Case IDs and case order.
- Primary evidence-policy PASS/FAIL/UNKNOWN verdicts.
- Native GHOSTCAP strict-success flags.
- Combined conservative verdicts.
- Fault-intervention verdicts.

Wall-clock evaluation-time fields are not expected to be identical and are not used as evidence of deterministic decisions.

## What this does not prove

- The 60 records are authored synthetic evidence packages, not 60 real-agent episodes.
- The 80 interventions are deterministic transformations of synthetic evidence, not live provider or production attacks.
- Source authority and independence groups are fixture declarations, not externally verified infrastructure facts.
- The WitnessBench evidence policy does not cryptographically verify signatures.
- No human labels have been independently adjudicated; predictions are not accuracy or performance results.
- No fair competitor baseline, external replication, production-provider integration, real Codex integration, or production safety result is claimed.
- The monitoring-coverage lease remains a research proposal, not an implemented feature.

The purpose of this run is to establish that the public pilot is executable and reproducible across the tested Python versions, and to give independent reviewers a fixed package to inspect. It does not establish that the hypothesis is true.

## Broader repository checks on the same commit

- Unit/API/runtime test matrix: Python 3.10, 3.11, and 3.12 passed.
- CodeQL: passed.
- Secret scanning: passed.
- Python code analysis: passed.
- Dependency audit: failed on the repository's existing Pillow 13.0.0 / CVE-2026-137940 finding. The finding remains visible; it has not been waived or suppressed.

## Reproducibility hashes

Python 3.12.16 manifest:

| Artifact | SHA-256 |
|---|---|
| Verifier-visible cases | `d19fe0bf17e2598ac27223610f247c06d842e98133567af5a3a80ed13c6d6cc8` |
| Runner | `dbe40667d5090e7e387ead98ad89585f5d5d4389bc07e4a3282a11f73278780a` |
| Predictions | `d572e0b9ff3aef947ab9eac2f5550935d9b6dda23ca92d28cb8cadeef20e12c5` |
| Interventions | `cc3cd0a57dfa0d27b4c3e8083102cb6b20be393ba1e23439842901bcfaaaf0b6` |

Downloaded workflow-artifact ZIP digests:

| Runtime | SHA-256 |
|---|---|
| Python 3.10.22 | `b6efd10b74eaff2182018058a268275fe644187239cd616369af069a0026893b` |
| Python 3.11.18 | `3d80656b2aa2128eebc4f32c52dca21f18325e75eeec8d5bba5ad8f2d80d555f` |
| Python 3.12.16 | `df757f7ad9d83ebedf8a4aff7a903e5757933dd96ae62d912a868d5584a536ae` |

The machine-readable run manifest is included in each GitHub Actions artifact. The workflow artifacts are retained by GitHub for a limited period; the hashes above allow the downloaded files to be checked.

## Next validation gate

1. Obtain two independent blind reviews of all 60 cases.
2. Adjudicate disagreements without forcing a verdict where evidence is insufficient.
3. Freeze labels separately from the verifier inputs.
4. Run fair signature-only, trace-only, final-state-only, naive-majority, and source-lineage baselines on identical inputs.
5. Only after those steps, report false-PASS, false-FAIL, UNKNOWN, and coverage metrics.
