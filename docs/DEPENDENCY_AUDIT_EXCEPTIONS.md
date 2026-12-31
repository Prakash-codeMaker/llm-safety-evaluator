# Temporary dependency-audit exception: Pillow ImageMath

**Advisory:** CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9  
**Affected package in CI:** Pillow 13.0.0  
**Temporary review deadline:** 2027-01-20  
**Owner:** GHOSTCAP maintainers

## Why the audit is currently blocked

The advisory affects Pillow's ImageMath integer division/modulo path when a mode-I image containing INT32_MIN is evaluated against a divisor of -1. This can terminate the Python process with a hardware divide exception.

The upstream fix was merged into Pillow's main branch in PR #10641 (commit `f1d7ae1`) on 2026-11-27, but the GitHub-reviewed advisory still lists no patched PyPI release. Pinning to a nonexistent release would not be a real remediation.

## Scope of this exception

The dependency audit temporarily ignores **only** CVE-2026-137940. All other advisories in the declared dependency trees remain blocking.

Before the audit runs, `scripts/check_pillow_imagemath_advisory_scope.py` enforces all of the following:

1. The installed dependency must remain exactly Pillow 13.0.0. Any version change forces a fresh review.
2. The exception expires on 2027-01-20. The guard fails on or after that date, so the exception cannot silently become permanent.
3. First-party Python source and installed Python dependency source are scanned for imports and calls into Pillow ImageMath / its vulnerable private extension surface. The guard fails closed on a match or unreadable Python source.

The vulnerable behavior requires application code to invoke the ImageMath divide/modulo interface on attacker-controlled mode-I pixels with the -1 operand. This repository's existing code does not need that API; it uses ordinary Pillow image operations. The guard is a scope-control measure, not a claim that the package is fixed.

## Removal criteria

As soon as Pillow publishes a release containing the merged upstream fix:

- remove `--ignore-vuln CVE-2026-137940` from `.github/workflows/tests.yml`;
- remove the temporary guard script and this exception record;
- update the Pillow dependency through its declared parent dependency constraints, where possible; and
- rerun the full dependency audit and test matrix.

Do not extend the deadline without verifying the upstream release state and re-reviewing reachability. Do not add any other vulnerability to this exception.

## Upstream references

- [GitHub-reviewed advisory GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
- [Pillow PR #10641: fix ImageMath division/modulo overflow](https://github.com/python-pillow/Pillow/pull/10641)
- [Merged upstream fix commit f1d7ae1](https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08)
