# Temporary dependency-risk exception

**Status:** temporary, narrowly scoped risk acceptance  
**Recorded:** 25 December 2026  
**Next review:** 3 January 2027  
**Affected dependency:** Pillow, installed transitively through the Streamlit frontend dependency tree  
**Advisory:** [CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)

## Finding

The current dependency audit resolves Pillow 13.0.0 and reports CVE-2026-137940. The GitHub-reviewed advisory identifies versions through 13.0.0 as affected and, as of 25 December 2026, lists no patched PyPI version.

The issue is specifically in Pillow's `ImageMath` integer division and modulo operations for signed 32-bit image values. A crafted TIFF can produce the triggering value; the crash requires application code to execute the affected ImageMath operation. This is a denial-of-service issue, not a demonstrated data disclosure or arbitrary-code-execution issue.

Pillow's upstream maintainers have merged the code fix in [Pillow PR #10641](https://github.com/python-pillow/Pillow/pull/10641). The Pillow 13.1.0 release issue currently targets 2 January 2027, but that release is not yet published and the target date is not a guarantee.

## Compensating controls and scope

- The repository's application and test source currently contain no `ImageMath` references.
- CI runs a source guard that fails if `ImageMath` is introduced under `backend/`, `frontend/`, `evaluation/`, `ghostcap_v06/` or `tests/`.
- The dependency audit suppresses only `CVE-2026-137940`; every other reported vulnerability continues to fail the audit.
- This exception does **not** make Pillow 13.0.0 patched, does not establish that all transitive third-party code is free of the affected API, and is not a production security approval.

Do not add image-processing features that invoke Pillow ImageMath while this exception is active. Treat this as a documented residual dependency risk.

## Removal criteria

1. Recheck the official Pillow release and GitHub advisory after 2 January 2027.
2. Upgrade to a stable Pillow release that contains the upstream fix; do not rely on an unreleased development build for production.
3. Re-run the complete test matrix and dependency audit.
4. Remove the `--ignore-vuln CVE-2026-137940` exception and the temporary source guard only after the stable fixed release is resolved by all supported installation paths.
5. If the upstream release is delayed or the affected API becomes reachable through an application path, reassess the exception immediately rather than extending it automatically.
