# Temporary dependency-audit exception

**Reviewed:** 2026-12-28  
**Next review due:** 2027-01-11  
**Status:** Temporary exception; not a claim that the dependency is patched.

## Exception

- **Package:** `Pillow` (transitive dependency resolved through Streamlit)
- **Resolved version in CI:** `13.0.0`
- **Advisory:** [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) / CVE-2026-137940
- **Severity:** Moderate (CVSS 5.7)
- **Affected versions:** 13.0.0 and earlier.
- **Patched PyPI release:** None listed by the GitHub-reviewed advisory as of 2026-12-28.

## What is vulnerable

Pillow's `ImageMath` integer division and modulo operations can crash the process for a signed 32-bit minimum pixel value divided or reduced by `-1`. The advisory explains that a crafted TIFF can supply a mode-`I` image containing that value. The vulnerable path requires application code to execute the relevant `ImageMath` operation; ordinary Pillow installation or standard image rendering alone is not the described trigger.

## Upstream fix versus released package

Pillow PR [#10641](https://github.com/python-pillow/Pillow/pull/10641) was merged into Pillow's upstream `main` branch on 2026-11-27 as commit `f1d7ae17507a9131ee5f7599dd045a6ef4d40e08`. The GitHub Advisory Database still lists **no patched package release** as of this review. We therefore do not claim that the PyPI package resolved by this project includes the upstream fix, and we do not pin production dependencies to an unreleased development commit.

## Project reachability review

The CI audit resolves Pillow 13.0.0 through the Streamlit frontend dependency tree. A repository code search found no direct `PIL` or `ImageMath` use, and the current Streamlit application does not implement an image-upload or ImageMath processing feature. This lowers the apparent reachability of this specific issue in the current application, but it is not a proof that all possible runtime or downstream code paths are safe.

A regression guard, `tests/test_pillow_imagemath_advisory_guard.py`, scans shipped application Python directories and fails if a direct `ImageMath` reference is introduced before reassessment. This is a source-level guard against direct use, not a substitute for a patched dependency.

## CI handling

The `dependency-audit` job temporarily ignores only `CVE-2026-137940` with `pip-audit --ignore-vuln`. All other reported findings remain blocking. The exception does not suppress all Pillow findings, all Streamlit findings, or the frontend dependency audit generally.

## Review and removal conditions

- Recheck the GitHub advisory and PyPI release status **by 2027-01-11**, even if no package update has been announced.
- Remove the `--ignore-vuln CVE-2026-137940` argument once an upstream Pillow release containing the fix is published and verified against the advisory and merged upstream fix.
- Update the resolved dependency, run the full dependency audit without an ignore, and delete this exception document and source guard once the issue is no longer applicable.
- Reassess immediately before adding any image-upload, TIFF-processing, or Pillow `ImageMath` feature.

## Source references

- GitHub Advisory Database: https://github.com/advisories/GHSA-rr9w-vmjp-9cg9
- Upstream fix PR: https://github.com/python-pillow/Pillow/pull/10641
- Upstream fix commit: https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08
