# Open-Source Release Checklist

Use this before creating a tagged public release. A public GitHub repository without a licence is visible source, not yet a clearly reusable open-source package.

## Repository and legal basics

- [x] Add an OSI-approved project licence (Apache-2.0).
- [x] Add first-party NOTICE and third-party dependency boundary.
- [x] Add citation metadata.
- [x] Add contribution instructions and code of conduct.
- [x] Add a private vulnerability reporting policy.
- [ ] Confirm the maintainer controls the rights to every file and contribution being licensed.
- [x] Run Gitleaks across the full repository history in CI; no findings on the release candidate.
- [ ] Review the full Git history for third-party material, provenance and rights before announcing the release.
- [x] Add a CycloneDX 1.6 SBOM generation workflow and validate it on GitHub Actions.
- [ ] Generate and archive a version-specific SBOM artifact for the first tagged release.
- [ ] Review third-party dependency licences; an SBOM is an inventory, not a licence review.
- [ ] Add a release tag only after maintainer rights/provenance review and a clean release CI run.

## Engineering and security

- [x] Add API contract tests for auth, bounds, score parsing path and unscored failures.
- [x] Add a headless Streamlit UI smoke test.
- [x] Install runtime/test dependencies in CI rather than only compiling source.
- [x] Add CodeQL workflow.
- [x] Add Dependabot for Python and GitHub Actions.
- [x] Add pip-audit job.
- [x] Add full-history secret scanning in CI.
- [x] Current release-candidate pip-audit job completed with no findings.
- [ ] Re-run and review the dependency audit at each future stable release.
- [ ] Run the application locally on a clean machine and capture a reproducible demo.
- [ ] Review secret handling, request-size limits, rate limiting and deployment model before any network exposure.
- [ ] Enable GitHub private vulnerability reporting in repository settings.
- [ ] Add branch protection requiring tests, secret scan and review before accepting outside contributions.

## Research evidence

- [x] Document intended use and limitations.
- [x] Add dataset card and experiment protocol.
- [x] Add a planning-only CLI default and call-count cap.
- [ ] Freeze corpus/protocol hashes before a live run.
- [ ] Run a budgeted live experiment and archive raw outputs privately.
- [ ] Complete independent annotation and agreement analysis.
- [ ] Record failures, false positives, false negatives and deviations.
- [ ] Obtain external review of threat model, construct validity and analysis.

## Current verified CI state — 12 December 2026

- [x] Python 3.10, 3.11 and 3.12 test matrix passes on latest main.
- [x] API contract tests and headless Streamlit smoke test pass.
- [x] pip-audit dependency audit passes.
- [x] CodeQL analysis passes.
- [x] Gitleaks full-history scan passes.
- [ ] The repository owner must still enable and verify a main-branch ruleset; the API returned no active rulesets.
- [ ] The repository owner must verify that private vulnerability reporting is enabled.
- [ ] Update the repository About description and topics manually; the current description is legacy and no topics are configured.

## Public presentation

- [x] Add a one-page project summary.
- [x] Add an event demo brief and safe demo sequence.
- [ ] Capture a real, reproducible demo recording after local validation.
- [ ] Add a project logo/banner only after deciding the visual identity and checking all asset licences.
- [ ] Create a tagged release with release notes and checksums/SBOM.
- [ ] Add a public project website or GitHub Pages only if it adds real value.
