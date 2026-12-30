# Dependency security status

**Last checked:** 2026-12-30  
**Status:** Open dependency finding; not suppressed or fixed.

## Pillow / CVE-2026-137940

GitHub's reviewed advisory lists Pillow versions through 13.0.0 as affected and lists no patched version as of this check: [GHSA-rr9w-vmjp-9cg9 / CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9). The defect is in `ImageMath` integer division/modulo: `INT32_MIN / -1` (or modulo) can raise a hardware exception when evaluated on a suitable mode-I image. This is a conditional denial-of-service path; the advisory does not say that every Pillow image decode triggers it.

Pillow's upstream release notes still list 13.1.0 as unreleased at the time of this check: [Pillow release notes](https://pillow.readthedocs.io/en/latest/releasenotes/index.html). The upstream release tracker lists January 2, 2027 as the scheduled date: [Pillow 13.1.0 release issue](https://github.com/python-pillow/Pillow/issues/10276). A scheduled release date is not a guarantee that a patched build will be published or that the advisory will be resolved; verify the actual release and patched version before changing the dependency.

## GHOSTCAP handling

- The finding remains visible in CI. No `pip-audit` ignore, vulnerability allowlist, risk acceptance, or false "fixed" claim has been added.
- The repository's main test discovery includes `tests/test_frontend_app.py`, so `requirements-test.txt` intentionally includes `frontend/requirements.txt` to keep that UI smoke test running. The core and frontend tests currently share the same CI environment; no dependency-isolation claim is made.
- The dependency audit still explicitly evaluates `frontend/requirements.txt`, where Pillow is currently resolved transitively through the frontend dependency tree.
- The published vulnerability trigger is specific to `ImageMath` integer divide/modulo on suitable attacker-controlled image data. Do not infer that GHOSTCAP is exploitable or not exploitable from the advisory alone. Confirm whether any application or transitive execution path calls those operators before making an exposure assessment.
- Do not pin an unreviewed development commit, replace Pillow with an unsupported fork, or suppress the alert solely to make CI green.

## Release gate

Until a patched Pillow version is available and verified, keep the finding open. When a patched version is published:
1. update the dependency resolution in a dedicated change;
2. run the full declared-tree audit and SBOM generation;
3. run frontend import/smoke tests and the full Python/observer suites;
4. review the upstream patch and confirm the resolved package version in the resolution report; and
5. retain this issue as a release note until the evidence is complete.

This document records a dependency alert, not a security audit or proof that the vulnerable code path is reachable or unreachable in GHOSTCAP.
