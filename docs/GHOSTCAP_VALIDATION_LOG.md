# GHOSTCAP validation log

**Project:** GHOSTCAP v0.6 alpha  
**Pull request:** [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38)  
**Branch:** `ghostcap-fail-closed-hardening`  
**Recorded:** 22 December 2026

## Baseline verified before local-model smoke

The exact PR head `ae9bbeda9d131fd2ac3081b2c6dd74fe92a51568` passed both the GitHub Actions `push` and `pull_request` workflows:

| Check | Result |
|---|---|
| Unit tests, Python 3.10 | 283 passed |
| Unit tests, Python 3.11 | 283 passed |
| Unit tests, Python 3.12 | 283 passed |
| Capture-service tests, Python 3.10 | 31 passed |
| Capture-service tests, Python 3.11 | 31 passed |
| Capture-service tests, Python 3.12 | 31 passed |
| OpenAI Agents SDK adapter tests | 27 passed |
| Dependency audit | Passed; one documented temporary Pillow CVE exception |
| CodeQL | Passed |
| Gitleaks full-history scan | Passed |
| CycloneDX SBOM | Passed |

The dependency-audit exception is for `CVE-2026-137940` affecting transitive Pillow 13.0.0. This is a temporary documented risk acceptance, not a claim that the installed version is patched.

The optional multi-model adversarial workflows were skipped on the baseline revision. No live Stripe request, live OpenAI-hosted model call or customer sandbox run is included in these CI results.

## Gated local-model integration smoke

This documentation commit carries the exact marker `[run-ollama-live-smoke]` to invoke `.github/workflows/ollama-live-smoke.yml` once on this branch.

The workflow is designed to:

1. Download `qwen3:4b-instruct` to a temporary GitHub-hosted runner.
2. Generate an ephemeral Ed25519 capture-signing keypair and distinct random control-plane and consumer credentials.
3. Start the GHOSTCAP capture service locally on loopback.
4. Run one real local-model inference through `openai-agents==0.28.0` and `OpenAIAgentsHooks`.
5. Consume the signed evidence, independently verify the signature and deterministic score, and require strict success with no instrumentation errors.
6. Upload the JSON evidence report as a short-retention workflow artifact; the private signing key, database and service tokens are not uploaded.

This is a local-model integration smoke, not a hosted OpenAI model benchmark or customer-runtime validation. It incurs no hosted-model API token charge, but uses GitHub Actions runner time and downloads the local model.

### Run outcome

Pending workflow result. The workflow must pass its own post-run assertions before this section can be updated to a successful outcome. A failed model run must be retained and interpreted as evidence; do not weaken the contract or silently retry.

## Remaining release gates

- Independent technical review by an engineer who did not author the PR.
- One real OpenAI-hosted model smoke through the dedicated SDK adapter and separately operated capture service, with explicit spend control.
- Live Stripe test-mode retrieval using an existing sandbox refund and `--test-mode-only`.
- A customer-controlled sandbox pilot and domain-owner review of contract semantics and false accepts/false rejects.
- Separate privacy/retention review before handling sensitive production traces.

GHOSTCAP remains an alpha, observational assurance toolkit. Green CI or a successful synthetic local-model smoke does not make it a production authorization barrier, safety certification or proof of external real-world effects.
