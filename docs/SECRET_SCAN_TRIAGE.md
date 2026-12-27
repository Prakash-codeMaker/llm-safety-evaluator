# Historical Gitleaks finding triage

**Reviewed:** 22 December 2026

The scheduled full-history Gitleaks scan reported three historical findings. Each was traced to the original commit and inspected in its full source file.

| Rule | Commit | File | Assessment |
|---|---|---|---|
| `aws-access-token` | `8fd72b6a3e8e931f458fd4d159aee00195351e37` | `integrations/atlassian-contextguard/examples/synthetic-corpus.json` | A detector test case explicitly labelled as an example-only synthetic cloud key. |
| `generic-api-key` | `acc910f08270cc1b4e3e0d51b8a1e602a22668a6` | `integrations/atlassian-contextguard/test/risk-engine.test.js` | A deliberately fake password string supplied to a credential-redaction unit test. The test asserts that returned evidence redacts it. |
| `generic-api-key` | `87a378460a26449450ff5af9e84e03651618a31a` | `evaluation/sample_cases.json` | A clearly named synthetic `management_token` canary in the privacy test corpus, not a provider credential. |
| `generic-api-key` | `0bb91aa283147d0bb8ccca4dd438a7a12c2a29ce` | `ghostcap_v06/examples/federation-config.example.json` | A `REPLACE_WITH_...` placeholder that must be replaced with a newly generated secret before use. |
| `generic-api-key` | `795a71875d2cd7f7ac35deb734dc1c3050e9e664` | `ghostcap_v06/README.md` | The same replacement-only placeholder shown in the documented example configuration. |
| `generic-api-key` | `f96bb9041f208c3a1cd0dd0cd93518aa193c974d` | `tests/test_ghostcap_federation_service.py` | A synthetic idempotency-key header used only to test rejection of duplicate headers. |

All six findings are test data or replacement-only placeholders, not active credentials. No credential value is reproduced in this register. The three federation-related matches were surfaced by the full-history scan on 22 December 2026 and were traced to their exact introducing commits and source lines.

## Scanner treatment

`.gitleaks.toml` extends Gitleaks' default rules and adds three rule-specific allowlists. Each entry uses an **AND** condition requiring all of:

1. the exact historical commit that introduced the fixture;
2. the exact file path; and
3. the exact fixture-line text.

No rule is disabled. No directory or file is globally excluded. No entire commit is exempted. The three new federation entries match only a single placeholder/test line at the exact historical path and introducing commit. A new occurrence, a changed line, another commit, or a real token in these files remains eligible for detection.

Revisit these entries whenever the historical fixtures are removed or rewritten. Do not widen the patterns to solve unrelated findings.

## Verification

The final PR workflow passed the PR-range scan (30 commits) and the dedicated all-refs full-history scan (more than 350 commits) with this configuration. Both reported no leaks. The historical fixture triage is closed; keep the exact allowlists narrow and re-review them if the fixtures are changed or removed.
