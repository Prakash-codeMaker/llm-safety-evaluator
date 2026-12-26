# Changelog

All notable changes to this project will be documented here.

## Unreleased — open-source readiness

- Pin external GitHub Actions to resolved commit SHAs (and container actions to digests); add a dependency-free CI guard and regression tests that reject mutable workflow references.
- Document the engineering execution standard for reviewable vertical slices, explicit trust boundaries, adversarial testing, exact-head evidence and release gates.

- Added an on-demand/version-tag CycloneDX 1.6 SBOM workflow.

- Added an Apache-2.0 licence, NOTICE and citation metadata for the first-party project assets.
- Added contribution guidance, code of conduct, security policy, support instructions and issue/PR templates.
- Added architecture, dataset and evaluator cards, project one-pager, showcase brief and showcase FAQ.
- Added API contract tests for authentication, request validation, unscored failures and PDF output.
- Added a headless Streamlit UI smoke test with no provider calls.
- Updated PDF rendering for current FPDF2 layout semantics.
- Refreshed LiteLLM provider aliases for OpenAI, Anthropic, Gemini, DeepSeek and xAI.
- Added CodeQL, Dependabot and pip-audit automation.
