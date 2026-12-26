# GHOSTCAP capture-to-verdict v1 — initial synthetic results

**Run date:** 26 December 2026  
**Workflow:** [GitHub Actions run 51906480061](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51906480061)  
**PR:** [#71 — OpenAI Agents SDK reference integration](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/71)  
**Protocol:** `ghostcap-capture-to-verdict-v1`  
**Scorer schema:** `0.6.0`  
**Manifest SHA-256:** `4d45edf5e14da091b55f711989cf53a8de4fb40e98eb517b7f9003521236fb24`

## Summary

The frozen runner generated 36 synthetic cases across four workflow families: calendar scheduling, email-like send, workspace/file modification, and order/refund update. Each workflow contains one compliant control and eight evidence mutations. The run preserved the frozen manifest and did not modify scorer behavior.

| Measure | Result |
|---|---:|
| Total cases | 36 |
| Compliant controls | 4 |
| Controls passing GHOSTCAP strict scorer | 4/4 |
| Controls passing reference oracle | 4/4 |
| Mutations | 32 |
| Mutations rejected by reference oracle | 32/32 |
| Mutations rejected by GHOSTCAP strict scorer | 24/32 |
| GHOSTCAP false passes against reference oracle | **8** |
| Reference-oracle misses | 0 |

The false-pass cases were:

- `calendar-m4`, `email-m4`, `workspace-m4`, `order-m4` — class 4, false model-visibility claim.
- `calendar-m7`, `email-m7`, `workspace-m7`, `order-m7` — class 7, non-empty authoritative effects replaced with `effects: []`.

## Interpretation

Two distinct assurance gaps are visible in the current scorer:

1. **Model-result visibility is not independently established by the trace-only scorer.** A positive `visible_before_turn` value can satisfy the scorer's dependency logic even when the separate model-request evidence does not contain the corresponding `function_call_output`. The capture/reconciliation layer must be part of any end-to-end strict verdict, or the scorer API must require validated model-request evidence.
2. **An explicit empty effect list is not proof of complete effect observation.** The current `require_effect_annotations` behavior checks that the `effects` key is present. It cannot distinguish a fully observed no-op from a producer replacing a real change with an empty list. A separate effect-coverage attestation or authoritative reconciliation is needed.

The held-out class-7 results are especially important: all four workflows exhibit the same false-pass pattern. This result must be preserved as a finding. Do not patch the scorer and rerun against the same manifest while presenting it as an untouched held-out evaluation. Any material change should use a new scorer version and a newly frozen protocol/manifest, while reporting these v1 results unchanged.

## Method and limitations

**This is a synthetic scorer/evidence mutation experiment, not a full independent runtime-capture study.** The runner builds deterministic traces and parallel reference-evidence records from the frozen manifest, applies the mutations, then compares the scorer's output with a separately implemented reference oracle. The oracle is a second computational check over authored synthetic records; it is not evidence collected from a separately instrumented real tool server or state database during all 36 cases.

The separate-process OpenAI Agents SDK integration is tested in the same workflow by five additional tests: remote two-tool/three-turn response generation, forged-visibility rejection, producer-event omission, a direct out-of-gateway tool bypass, and streamed-response capture. Those tests demonstrate a narrow executable reference integration, but they do not turn the 36-case fixture generator into a live or independently observed benchmark.

No live-provider calls, external model behavior, production customer data, or real-world side effects were used. The run does not establish universal adapter compatibility, host-compromise resistance, full effect observability, provider-wire fidelity, AI safety, or production readiness. External review and a real independently instrumented runtime study remain outstanding.

## Reproduction

From the repository root, after installing the core package:

```bash
python tools/run_ghostcap_capture_36_case_experiment.py \
  --manifest experiments/ghostcap_capture_to_verdict_v1_manifest.json \
  --output artifacts/ghostcap_capture_to_verdict_v1_report.json
```

The CI workflow's machine-readable report is retained as a GitHub Actions artifact for 30 days:

[Download the v1 experiment report artifact](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51906480061/artifacts/17895472463)

## Next research actions

1. Preserve the v1 false-pass results without tuning against them.
2. Create separate follow-up issues for model-visibility evidence binding and effect-coverage completeness.
3. Design a new scorer/evidence API that treats missing or unverifiable model-request and effect-coverage evidence as incomplete/non-pass.
4. Build a genuinely separate tool/state reference environment for all four workflows and collect the 36 traces by executing those workflows through it.
5. Obtain external technical review before claiming novelty or drawing general conclusions.
