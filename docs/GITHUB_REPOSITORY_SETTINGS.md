# GitHub Repository Settings — Final Maintainer Checklist

This document covers settings that cannot be changed by editing files in the repository.

**Live audit: 12 December 2026.** The repository's GitHub API returned an empty ruleset list. The current About description is still the legacy text describing an automated compliance/auditing platform, and the repository has no discoverability topics configured. The integration could not verify private vulnerability reporting. Treat these settings as outstanding until the owner completes and rechecks them in GitHub.

## 1. Repository About section

Open the repository's **About** settings in the upper-right area of the GitHub repository page.

### Recommended description

> Research pilot for LLM privacy evaluation: paired context ablation, blinded human-review tooling, and a local LLM red-teaming demo.

This is deliberately narrower than the previous wording. The project does not yet have live-model results, an independently validated benchmark or a production security certification.

### Recommended topics

Add these topics:

- `llm-evaluation`
- `llm-privacy`
- `ai-safety`
- `red-teaming`
- `prompt-injection`
- `reproducible-research`
- `python`
- `fastapi`
- `streamlit`
- `litellm`

Do not add `benchmark` or `production-ready` as topics until the corresponding evidence exists.

## 2. Private vulnerability reporting

In **Settings → Security**, enable GitHub's Private vulnerability reporting feature if the option is available. The repository's `SECURITY.md` already tells reporters not to post vulnerabilities publicly.

Confirm the setting by checking that the repository displays a private vulnerability reporting route in its Security tab. The Gitleaks workflow is not a replacement for a private disclosure channel. **Current status:** not verified through the connected repository API; treat as outstanding.

## 3. Protect the main branch

In **Settings → Rules → Rulesets** (or Branches → Branch protection rules), create a rule targeting `main`.

Recommended settings (none were returned by the rulesets API during the 12 December 2026 audit):
- Require a pull request before merging.
- Require the following checks to pass:
  - `unit-tests (3.10)`
  - `unit-tests (3.11)`
  - `unit-tests (3.12)`
  - `dependency-audit`
  - `Analyze Python code` (CodeQL)
  - `Scan repository history for secrets` (Gitleaks)
- Require conversation resolution before merging.
- Block force pushes and branch deletion.
- Allow administrators to bypass only when necessary for recovery.

The repository is currently maintained by one primary owner. Do not make a one-approval requirement mandatory until another trusted maintainer/reviewer is available, because the pull request author cannot approve their own change.

## 4. Verify licence and contribution rights

The default branch now contains an Apache-2.0 licence and GitHub recognises it. Before promoting the project widely, the maintainer must still confirm:
- they control the rights to the first-party code and documentation;
- no employer, university, client or project agreement restricts redistribution;
- no third-party code, logos, screenshots, diagrams or datasets were copied without permission; and
- every future contribution is intentionally submitted under the repository's contribution terms.

The Apache-2.0 licence does not relicense third-party packages. Their own licence terms still apply.

## 5. Release hygiene

Before creating a version tag:
1. Run the full test suite from a clean clone.
2. Review the latest dependency audit.
3. Generate and retain a software bill of materials (SBOM).
4. Review the repository history and all third-party content.
5. Confirm the README, dataset card, evaluator card and limitations still match the implementation.
6. Create a release only after the empirical status is clearly labelled. A software release is not a research result.

Do not describe the 20-case pilot as a validated benchmark, or claim that context minimisation has reduced leakage until a live, reproducible experiment supports that conclusion.

## 6. Optional presentation polish

A GitHub social-preview image and project website can help discovery, but they are optional. Only use first-party or properly licensed graphics. Do not delay the technical release for decorative branding.

## 7. Final metadata values to paste

**Repository description:**

> Open-source research pilot for LLM privacy evaluation: paired context ablation, blinded human-review tooling, and a local LLM red-teaming demo.

**Topics:** `llm-evaluation`, `llm-privacy`, `ai-safety`, `red-teaming`, `prompt-injection`, `reproducible-research`, `python`, `fastapi`, `streamlit`, `litellm`.

Do not describe the project as a certified compliance platform, validated benchmark or production-ready service.
