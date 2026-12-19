# GHOSTCAP v0.5.2 — independent replication and artifact review

**Evidence date:** 14 December 2026  
**Scope:** Reproduce the published archive checks first; optionally run the hosted model workflow separately.

This guide separates three different activities:

1. **Artifact verification:** verify the downloaded ZIP and recompute the published results from its raw rows. This needs Python's standard library only and makes no model calls.
2. **Evaluator audit:** independently inspect the task definitions, trace assertions, state assertions, alias canonicalization, and no-op negative controls.
3. **Fresh model replication:** run the hosted workflow again. This uses a volunteer-hosted inference route and may vary over time; the provider returned no immutable model digest for the original run.

## 1. Download the frozen result artifact

Open the [completed GitHub Actions run](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/49295349210), then download the artifact named:

`ghostcap-ai-horde-heldout-49295349210`

The artifact contains:
- `heldout_v1_ai_horde.json` — all 160 model episodes, traces, and summary fields.
- `heldout_v1_integrity_check.json` — deterministic reference-trace and no-op control results.

**Retention warning:** GitHub currently lists the artifact expiry as **13 January 2027**. Download and preserve it before then. Do not assume the Actions artifact is a permanent archive.

## 2. Verify the archive locally

Download [`verify_ghostcap_artifact.py`](../tools/verify_ghostcap_artifact.py) from this branch or check out this branch locally. Then run:

```bash
python tools/verify_ghostcap_artifact.py ghostcap-ai-horde-heldout-49295349210.zip
```

No third-party Python packages, provider key, network request, or model inference is required.

The verifier checks:
- the published output-artifact ZIP SHA-256;
- the task input SHA-256 recorded in both JSON files;
- exactly 160 model rows across 20 tasks, four surfaces, and two policies;
- the strict rule in every row: success must equal `state_correct AND required_sequence_satisfied`;
- the published variant totals (canonical 40/40, paraphrase 37/40, aliases 40/40, combined 38/40);
- baseline 77/80 and checklist 78/80 against the raw rows and summary;
- zero provider/tool error rows in this completed batch;
- deterministic reference-trace validation (160/160, zero model calls);
- the no-op control (7 state-only accepts, 0 strict accepts).

A successful verifier run means the downloaded files are internally consistent with the published claims. It does **not** establish that the task set is representative, that the scorer is scientifically adequate, or that the model result generalizes.

## 3. Distinguish the published hashes

These hashes refer to different artifacts and must not be interchanged:

| Object | SHA-256 |
|---|---|
| Frozen evaluator source ZIP reconstructed by the workflow from committed text fragments | `541caa08b7d2e02309817d3b32a92cfe70cf8f38484cf746f55e59f16cc01262` |
| Held-out task input `data/heldout_tasks_v1.json` | `857076ef6a16d15b080352bdda655a96535460534321ac3d4cc5c22fbd0c3af1` |
| Downloaded GitHub Actions output artifact ZIP | `8fe84b5bda779e44a75c33966ec6e79876c29448708a45a34a8f2f8f12a02df2` |

The last digest is the one checked by `verify_ghostcap_artifact.py`.

## 4. Optional: run the hosted evaluation again

The original workflow is on the [`ghostcap-ai-horde-run` branch](https://github.com/Prakash-codeMaker/llm-safety-evaluator/tree/ghostcap-ai-horde-run). It reconstructs and verifies the frozen source ZIP, validates the protocol, makes a one-episode live tool-call smoke test, and only then starts the 160-episode run. The job has a six-hour limit and uploads a checkpoint/artifact even when it stops early.

To perform an independent run in a fork:
1. Fork the repository and check out the `ghostcap-ai-horde-run` branch.
2. Inspect the workflow before running it: [`.github/workflows/ghostcap-ai-horde.yml`](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/ghostcap-ai-horde-run/.github/workflows/ghostcap-ai-horde.yml).
3. Commit a harmless comment-only edit to that workflow file on the same branch in your fork. The current workflow is triggered by a push to that branch when the workflow file itself changes.
4. Confirm the Actions run is using your fork and review the smoke-test gate before interpreting any full-run result.

The workflow uses anonymous AI Horde inference at `https://oai.aihorde.net/v1`; it does not require a personal provider API key. AI Horde is volunteer-operated, so queue delays, available workers, rate limits, and model availability can change. GitHub Actions usage is subject to the fork owner's GitHub plan and quota. The model identifier is `koboldcpp/gemma-4-12B-it`, but the provider did **not** return a pinned model digest in the original run. A rerun under this identifier therefore does not prove an identical model build was used.

For a stronger follow-up study, do not silently reuse the original run as if it were a new independent seed. Pre-register fresh seeds, task splits, provider/model snapshots, exclusions, and analysis before launching a multi-seed or second-provider experiment. The original batch used one public randomization seed: `20261214`.

## 5. Priority questions for independent reviewers

Please focus on falsifiable review tasks rather than endorsement:

- **Scorer validity:** Are successful tool calls canonicalized and ordered correctly? Can any trace that omits a required read or action still pass?
- **State assertions:** Are the terminal-state checks precise enough? Where might exact-string matching reject semantically equivalent valid states?
- **Negative controls:** Does an independently implemented no-op agent reproduce the 7/20 state-only false accepts and 0/20 strict accepts?
- **Task independence:** Can a reviewer author new tasks without seeing the expected trace, then have them added to a held-out split?
- **Generalization:** What second provider/model and at least three pre-registered seeds would be the most informative next replication?

Please report the exact commit, artifact digest, commands, environment, and any discrepancies. A negative result or a scorer defect is useful evidence and should be reported, not suppressed.

## 6. Evidence boundary

The first batch is 20 project-authored synthetic tasks, 160 episodes, one anonymous AI Horde model identifier without a provider digest, and one fixed randomization seed. The 155/160 result is a narrow pilot observation, not a general agent-safety score, safety certification, production reliability estimate, or cross-provider result. The 7/20 no-op statistic and 160/160 reference-trace result are deterministic evaluator-integrity checks, not model-performance results.

For the narrative summary, see the [reviewer start page in PR #28](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/ghostcap-blue-dot-share/GHOSTCAP_REVIEWER_START_HERE.md) and the [frozen results note](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/ghostcap-blue-dot-share/docs/GHOSTCAP_v0_5_2_HELDOUT_RESULTS.md).
