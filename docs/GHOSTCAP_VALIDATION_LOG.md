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

### Run outcome — passed

- **Source commit tested:** `752964daae997ab0c4a4844588ef840b5ddcddd7`
- **Workflow run:** [#51058401144](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51058401144)
- **Model:** `qwen3:4b-instruct` via local Ollama
- **Outcome:** passed the workflow's complete post-run assertions
- **Evidence artifact:** [`ghostcap-qwen3-signed-smoke-51058401144`](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51058401144/artifacts/17545524110), artifact ID `17545524110`, 3,847 bytes

The log states: `Live smoke test completed with strict_success=true` and `PASS: Qwen3 inference produced consumed, signed evidence and strict_success=true.`

The workflow independently checked that the run completed, capture status was `consumed`, the Ed25519 signature verified, strict success was true, all required scorer dimensions passed, capture diagnostics were flushed, instrumentation errors were empty, and the unrelated protected calendar event was unchanged.

This is a successful real local-model inference through the OpenAI Agents SDK adapter and the separate capture-service path. It is **not** an OpenAI-hosted model result, a representative benchmark, or customer-runtime validation.

## Prepared OpenAI-hosted SDK smoke gate

The dedicated `.github/workflows/openai-agents-signed-smoke.yml` is now committed
on the PR branch. It is intentionally not triggered by this documentation/workflow
commit. It requires all of the following before it will run: a protected GitHub
Environment named `openai-live-smoke` with required reviewers configured and
`OPENAI_API_KEY` stored as an environment secret; the `GHOSTCAP_OPENAI_MODEL`
repository variable; `GHOSTCAP_OPENAI_SMOKE_APPROVED=true` only after a provider-side
spending limit is active; and a future commit message containing
`[run-openai-sdk-smoke]`.

The workflow performs one OpenAI-hosted inference through the actual OpenAI Agents
SDK adapter, local ephemeral capture service, Ed25519 verification and deterministic
strict scorer. Its five-turn ceiling is not a guaranteed dollar cap. No OpenAI-hosted
inference was initiated by adding this workflow.

## Remaining release gates

- Independent technical review by an engineer who did not author the PR.
- One real OpenAI-hosted model smoke through the dedicated SDK adapter and separately operated capture service, with explicit spend control.
- Live Stripe test-mode retrieval using an existing sandbox refund and `--test-mode-only`.
- A customer-controlled sandbox pilot and domain-owner review of contract semantics and false accepts/false rejects.
- Separate privacy/retention review before handling sensitive production traces.

GHOSTCAP remains an alpha, observational assurance toolkit. Green CI or a successful synthetic local-model smoke does not make it a production authorization barrier, safety certification or proof of external real-world effects.

## Latest PR-head verification — 22 December 2026

**Exact PR head:** `2614be84148ac5a48289a53e67ca0cd2e75d7434`  
**PR state:** open, unmerged, mergeable; base branch `main`.

Both GitHub Actions trigger paths completed successfully on this exact head.

| Check | Push run | Pull-request run | Result |
|---|---:|---:|---|
| Tests | [#51062494410](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51062494410) | [#51062503639](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51062503639) | Passed |
| CodeQL | [#51062494307](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51062494307) | [#51062503568](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51062503568) | Passed |
| Full-history secret scan | [#51062494335](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51062494335) | [#51062503579](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51062503579) | Passed |
| CycloneDX SBOM | [#51062494304](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51062494304) | [#51062503705](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51062503705) | Passed |

The push Tests run recorded:

- Unit tests: **283 tests ran on each of Python 3.10, 3.11 and 3.12**; two optional-SDK tests were skipped in each general matrix job because the optional `openai-agents` dependency is not installed in that matrix.
- Capture-service suite: **31 tests passed on each of Python 3.10, 3.11 and 3.12**.
- Dedicated OpenAI Agents SDK adapter job: **27 tests passed**, including the pinned `RunHooksBase` compatibility assertion.
- Dependency audit: passed with **one ignored advisory**, `CVE-2026-137940` (Pillow 13.0.0). The workflow explicitly ignores this single advisory; the installed version is not being represented as patched.

On this head, the opt-in OpenAI-hosted SDK smoke, local Ollama signed smoke and model-specific adversarial workflows were **skipped**. The OpenAI-hosted job was skipped because the opt-in conditions were not met; no hosted inference or provider charge was initiated. Skipped model workflows are not model results.

The earlier successful local Qwen3 signed SDK smoke remains the available live-model integration evidence: [Actions run #51058401144](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51058401144), artifact [#17545524110](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51058401144/artifacts/17545524110). It used a synthetic in-memory calendar and is not an OpenAI-hosted run or a customer-runtime pilot.

## OpenAI-hosted smoke: outstanding operator gate

Before deliberately triggering the one-task hosted smoke:

1. Configure the GitHub Environment `openai-live-smoke` with required reviewers and store `OPENAI_API_KEY` as an environment secret.
2. Set repository Actions variable `GHOSTCAP_OPENAI_MODEL` to an explicit provider model ID.
3. Configure a provider-side project spending limit before setting `GHOSTCAP_OPENAI_SMOKE_APPROVED=true`.
4. Only after these controls are verified, push a dedicated commit whose message contains `[run-openai-sdk-smoke]`.

The workflow uses a five-turn ceiling, but that is **not** a guaranteed monetary cap. Never put the API key in a commit, issue comment, workflow input or chat. The smoke's tools operate on an in-memory calendar only.

## Remaining non-CI release gates

- Independent review by an engineer who did not author the PR; the PR still has no formal review submission.
- One OpenAI-hosted smoke through the dedicated SDK adapter and signed capture pipeline.
- Live Stripe test-mode retrieval against an existing sandbox refund, using `--test-mode-only`.
- A customer-controlled sandbox pilot with a domain owner reviewing workflow semantics and false accepts/false rejects.
- Privacy, retention and operational review before any sensitive production traces are handled.

The PR remains **open and unmerged**. These checks establish the automated paths actually exercised on this SHA; they do not establish production readiness, real-world action truth, safety certification or customer validation.

## Agents SDK 0.29.0 forward-compatibility check — passed

**Exact tested commit:** `89294e28dd61ae75208589205515bdaf782cfcd6`  
**PR:** [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38)

The OpenAI Agents SDK published version `0.29.0` on 21 December 2026, after the reproducible integration pin `0.28.0`. Rather than silently changing the pinned extra, the Tests workflow now keeps the `0.28.0` adapter job and adds a distinct forward-compatibility job for `0.29.0`.

The new `openai-agents-forward-compat (0.29.0)` job passed on the exact commit. It:
- installed GHOSTCAP without the `0.28.0` optional extra and installed `openai-agents==0.29.0`;
- verified `OpenAIAgentsHooks` remains a subclass of the SDK's `RunHooksBase`;
- ran the complete OpenAI Agents SDK adapter suite: **27 tests passed**;
- ran the live-smoke planner in dry-run mode without provider inference.

The pinned `openai-agents-adapter` job for `0.28.0` also passed, including its hook-subclass check, 27 adapter tests and dry-run planner. No provider request was made by either adapter job.

Both `push` and `pull_request` Actions runs passed on this exact commit:
- Push Tests: [#51065901266](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51065901266)
- Pull-request Tests: [#51065910753](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51065910753)
- Push CodeQL: [#51065901787](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51065901787)
- Pull-request CodeQL: [#51065910502](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51065910502)
- Push secret scan: [#51065908846](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51065908846)
- Pull-request secret scan: [#51065910491](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51065910491)
- Push SBOM: [#51065901248](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51065901248)
- Pull-request SBOM: [#51065910925](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51065910925)

The general Python matrix ran **283 tests on each of Python 3.10, 3.11 and 3.12**, with two optional-SDK tests skipped in each general matrix because the optional SDK was not installed there. The dedicated adapter jobs cover the SDK integration. The capture-service matrix passed **31 tests on each Python version**. Dependency audit passed with the single documented ignored Pillow advisory `CVE-2026-137940`. CodeQL, Gitleaks and SBOM passed.

The optional local Ollama and model-family workflows, plus the OpenAI-hosted live smoke, were skipped. These are not model-inference results. No paid OpenAI inference or live Stripe request was made.

**Dependency decision:** keep `0.28.0` as the explicitly pinned default for reproducibility for now; `0.29.0` is verified as forward-compatible by this CI lane. A future default-pin change should be a deliberate dependency update with a full release/test review, not an inference from the compatibility job alone.

## Exact-head verification — 22 December 2026 (prospect-dossier update)

**Verified code/documentation head:** `3adbbc6a2a61db46fa07538e0102a43ceaa39f1a`  
**PR:** [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38) — open, unmerged, mergeable.

Both push and pull-request Actions workflows completed successfully on this exact head.

- Push Tests: [#51066508437](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51066508437) — all nine jobs passed, including the pinned `0.28.0` adapter, the `0.29.0` forward-compatibility lane, Python 3.10/3.11/3.12 unit tests, capture-service tests and dependency audit.
- Pull-request Tests: [#51066529536](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51066529536) — all nine jobs passed.
- Push CodeQL: [#51066508389](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51066508389) — passed.
- Pull-request CodeQL: [#51066529478](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51066529478) — passed.
- Push secret scan: [#51066508424](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51066508424) — passed.
- Pull-request secret scan: [#51066529514](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51066529514) — passed.
- Push SBOM: [#51066508401](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51066508401) — passed.
- Pull-request SBOM: [#51066529458](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51066529458) — passed.

The test matrix retains the following transparent qualifications: 283 tests ran on each Python version, with two optional-SDK tests skipped in each general unit-test job; the dedicated SDK jobs run the full 27-test adapter suite against both 0.28.0 and 0.29.0. The capture-service matrix passed 31 tests on each Python version. Dependency audit passed with only the documented temporary ignored Pillow advisory `CVE-2026-137940`.

The OpenAI-hosted smoke and optional local-model suites were skipped; no paid model call was made. No live Stripe request, independent review or customer sandbox integration is claimed by these results.

The same day, the prospect dossier added a third-wave list (Indus AI/IndusLabs, dialque and CapEngage) based on company-published workflow/integration pages and official contact routes. Tailored Gmail drafts were prepared only; no unsolicited messages were sent.
