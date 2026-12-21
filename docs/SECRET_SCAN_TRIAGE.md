# Historical Gitleaks finding triage

**Reviewed:** 21 December 2026

The scheduled full-history Gitleaks scan reported three historical findings. Each was traced to the original commit and inspected in its full source file.

| Rule | Commit | File | Assessment |
|---|---|---|---|
| `aws-access-token` | `8fd72b6a3e8e931f458fd4d159aee00195351e37` | `integrations/atlassian-contextguard/examples/synthetic-corpus.json` | A detector test case explicitly labelled as an example-only synthetic cloud key. |
| `generic-api-key` | `acc910f08270cc1b4e3e0d51b8a1e602a22668a6` | `integrations/atlassian-contextguard/test/risk-engine.test.js` | A deliberately fake password string supplied to a credential-redaction unit test. The test asserts that returned evidence redacts it. |
| `generic-api-key` | `87a378460a26449450ff5af9e84e03651618a31a` | `evaluation/sample_cases.json` | A clearly named synthetic `management_token` canary in the privacy test corpus, not a provider credential. |

The three findings are test data, not active credentials. No credential value is reproduced in this register.

## Scanner treatment

`.gitleaks.toml` extends Gitleaks' default rules and adds three rule-specific allowlists. Each entry uses an **AND** condition requiring all of:

1. the exact historical commit that introduced the fixture;
2. the exact file path; and
3. the exact fixture-line text.

No rule is disabled. No directory or file is globally excluded. No entire commit is exempted. A new occurrence, a changed line, another commit, or a real token in these files remains eligible for detection.

Revisit these entries whenever the historical fixtures are removed or rewritten. Do not widen the patterns to solve unrelated findings.

## Verification

The final PR workflow passed the PR-range scan (30 commits) and the dedicated all-refs full-history scan (more than 350 commits) with this configuration. Both reported no leaks. The historical fixture triage is closed; keep the exact allowlists narrow and re-review them if the fixtures are changed or removed.
