# Temporary dependency-audit exception

**Reviewed:** 2026-12-28  
**Status:** Temporary exception; not a claim that the dependency is patched.

## Exception

- **Package:** `Pillow` (transitive dependency in the Streamlit frontend dependency tree)
- **Advisory:** [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) / CVE-2026-137940
- **Severity:** Moderate (CVSS 5.7)
- **Affected versions:** Pillow 13.0.0 and earlier, according to the GitHub-reviewed advisory.
- **Patched release:** None listed by the GitHub Advisory Database as of 2026-12-28.

## Reachability assessment

The advisory concerns a process crash in Pillow's `ImageMath` integer divide/modulo operations for a particular signed-32-bit edge case. The vulnerable operation requires application code to call those operations on a mode-`I` image containing `INT32_MIN` with a divisor of `-1`.

The dependency audit reaches Pillow through the declared Streamlit frontend dependency. A repository code search for `from PIL` and `ImageMath` returned no matches. The current project code therefore does not appear to invoke the vulnerable `ImageMath` path. This is a reachability review, not a claim that the installed Pillow package is fixed or that every transitive dependency path is safe.

## CI handling

The `dependency-audit` job temporarily passes only `CVE-2026-137940` to `pip-audit --ignore-vuln`. All other reported vulnerabilities remain blocking. The exception is deliberately specific; it does not suppress all Pillow findings or all findings for the frontend.

## Removal condition

Remove the `--ignore-vuln CVE-2026-137940` argument as soon as an upstream Pillow release containing the fix is published and verified against the advisory and upstream fix. At that point, update the dependency resolution as needed, run the full dependency audit, and delete this exception document.

## Source references

- GitHub Advisory Database: https://github.com/advisories/GHSA-rr9w-vmjp-9cg9
- Upstream Pillow issue/patch reference: https://github.com/python-pillow/Pillow/pull/10641
