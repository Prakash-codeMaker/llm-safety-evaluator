# Dependency security status

**Last checked:** 2026-12-30  
**Status:** Open dependency finding; not suppressed or fixed.

## Pillow / CVE-2026-137940

GitHub's reviewed advisory lists Pillow versions through 13.0.0 as affected and lists no patched version as of this check: [GHSA-rr9w-vmjp-9cg9 / CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9). The defect is in `ImageMath` integer division/modulo: `INT32_MIN / -1` (or modulo) can raise a hardware exception when evaluated on a suitable mode-I image. This is a conditional denial-of-service path; the advisory does not say that every Pillow image decode triggers it.

Pillow's upstream release notes still list 13.1.0 as unreleased at the time of this check: [Pillow release notes](https://pillow.readthedocs.io/en/latest/releasenotes/index.html). The upstream release tracker lists January 2, 2027 as the scheduled date: [Pillow 13.1.0 release issue](https://github.com/python-pillow/Pillow/issues/10276). A scheduled release date is not a guarantee that a patched build will be published or that the advisory will be resolved; verify the actual release and patched version before changing the dependency.

## GHOSTCAP handling

- The finding remains visible in CI. No `pip-audit` ignore, vulnerability allowlist, risk acceptance, or false "fixed" claim has been added.
- The repository's main test discovery includes `tests/test_frontend_app.py`, so `requirements-test.txt` intentionally includes `frontend/requirements.txt` to keep that UI smoke test running. The core and frontend tests currently share the same CI environment; no dependency-isolation claim is made.
- The latest exact-head dependency-audit log confirms the dependency path: `requirements-test.txt` includes `frontend/requirements.txt`; its `streamlit>=1.30,<2.0` dependency resolves `pillow<14,>=9.2.0`. Pillow is therefore **transitive through Streamlit**, not declared directly by the PostgreSQL observer extra. Evidence: [PR #137 Tests run #52794268597](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52794268597).
- The published vulnerability trigger is specific to `ImageMath` integer divide/modulo on suitable attacker-controlled image data. Do not infer that GHOSTCAP is exploitable or not exploitable from the advisory alone. Confirm whether any application or transitive execution path calls those operators before making an exposure assessment.
- Do not pin an unreviewed development commit, replace Pillow with an unsupported fork, or suppress the alert solely to make CI green.

## Upstream fix status — checked 2026-12-30

Pillow merged the fix for the affected ImageMath I-mode integer division/modulo edge case in [upstream PR #10641](https://github.com/python-pillow/Pillow/pull/10641), merge commit [`f1d7ae17507a9131ee5f7599dd045a6ef4d40e08`](https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08). The PR is assigned to the Pillow 13.1.0 milestone. The upstream release tracker currently schedules 13.1.0 for January 2, 2027 ([release issue #10276](https://github.com/python-pillow/Pillow/issues/10276)), but it is still an open release task, not a published package.

As of this check, the official PyPI release list still shows 13.0.0 as the latest release, and GitHub's reviewed advisory still lists no patched version. Therefore the upstream source fix exists, but there is **not yet a published patched Pillow wheel** to select in GHOSTCAP's dependency resolution. Do not treat the merged development-branch commit or planned release date as a resolved dependency alert.

The vulnerability is a conditional local denial-of-service risk: it requires the affected `ImageMath` operation to execute on suitable mode-I image data with the `INT32_MIN / -1` or modulo edge case. This is narrower than arbitrary image decoding. That narrower trigger can inform a documented exposure assessment, but it does not make the dependency audit finding disappear.

When Pillow 13.1.0 is published, verify the exact PyPI artifact version and advisory status, inspect the released patch, update the resolution in a dedicated dependency change, then rerun the full audit, SBOM, frontend smoke tests and Python/observer suites. Keep the alert open until those checks confirm the fixed version is actually resolved.

## Release gate

Until a patched Pillow version is available and verified, keep the finding open. When a patched version is published:
1. update the dependency resolution in a dedicated change;
2. run the full declared-tree audit and SBOM generation;
3. run frontend import/smoke tests and the full Python/observer suites;
4. review the upstream patch and confirm the resolved package version in the resolution report; and
5. retain this issue as a release note until the evidence is complete.

This document records a dependency alert, not a security audit or proof that the vulnerable code path is reachable or unreachable in GHOSTCAP.
