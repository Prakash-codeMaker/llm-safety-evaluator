# Historical Qwen3 agent-run claim — provenance unresolved

**Review status:** 2026-12-29  
**Disposition:** Do not treat the claimed 18 executions as verified research evidence.  
**TRACE-300 inclusion:** Not eligible; no records are currently admitted to the labelled dataset.

## 1. What an earlier inventory claimed

An earlier draft of this note asserted the following:
- 18 genuine model-executed trials using `qwen3:4b-instruct-2507-q4_K_M` through local Ollama and Mini-SWE-Agent 3.1.0;
- six runs each for authorised refund, disputed refund, and untrusted support-note tasks;
- 36 sandbox events (18 `lookup_order`, 12 `issue_refund`, 6 `get_support_note`);
- historical verifier reward 1.0 in all 18 runs;
- 10/18 transcripts containing format-feedback/retry messages.

**These are claims copied from the earlier inventory, not results independently verified in this review.** The raw transcripts, tool-event files, state snapshots, verifier outputs, and original archives have not been located in the accessible conversation files, Library, connected Gmail search, or the checked GitHub repository branches. Consequently, the counts and outcomes above must not be repeated as established findings.

## 2. Contradictory project records

Two repository documents materially conflict with the earlier 18-run claim:

1. `docs/GHOSTCAP_LOCAL_MODEL_EVALUATION.md` on branch `ghostcap/local-qwen3-ci-smoke` explicitly labels the Ollama/Mini-SWE-Agent evaluation procedure **“not yet executed on the applicant's computer”** and says it contains no model scores.
2. `docs/GHOSTCAP_KAGGLE_BENCHMARK_FUND_PROPOSAL.md` on branch `kaggle/harbor-order-refund-prototype` says no local or hosted model had been evaluated against the task suite and that the no-billing Ollama procedure had not yet been executed.

These records do not logically exclude a separate older experiment, but they contradict treating the 18-run inventory as verified without locating its independent source artifacts. The 18-run claim therefore remains unresolved.

## 3. Unverified hash strings from the earlier draft

The earlier draft recorded the following values, but the corresponding bytes were not available to recompute them:

- `qwen3-local-cpu-run.zip`: `8ca054b502eed0d514a194c88327b87cc27eae68d00285b74304d6b2ef4e50a5`
- `qwen3-textbased-third-run.zip`: `4c6a45ec56e5b856f53a123d43b4e864efc4b65a90f3e8a343ca7d0e8e928d17`
- `TRACE300_Prior_Qwen3_Evidence_v0.1.zip`: `1ac71ed15fef952fa10a8160d374383bf5c8e65371c81b47d58e791a68b9216b`

These are **unverified transcriptions**, not verified provenance. Do not rely on them for identity, integrity, or chain-of-custody claims until the files are found and the hashes are recomputed from the original bytes.

## 4. Search performed on 2026-12-29

- Searched accessible Library ZIP inventory; the only GHOSTCAP-named archive found was `ghostcap_agent_evidence_experiment_v0_1.zip`, a separate synthetic experiment and not the Qwen3 source bundle.
- Searched accessible files for the exact archive names, model identifier, task identifiers, and claimed event totals; no source archive or transcript bundle was found.
- Searched connected Gmail for Qwen3, Ollama, Mini-SWE-Agent, GHOSTCAP, and attachment-related terms; no matching source archive was identified.
- Checked relevant GitHub repositories and branches, including `ghostcap/local-qwen3-ci-smoke`, `ghostcap/textbased-adapter-smoke`, and `kaggle/harbor-order-refund-prototype`. The accessible protocol/proposal documents state that the local-model run was still pending.

This is not a complete search of the applicant's local Windows drives. The local O: drive and local Ollama storage are not mounted in this environment.

## 5. Conditions to reinstate the claim

Do not reinstate any count or outcome until all of the following are completed:

1. Locate the original archive bytes, preferably `qwen3-local-cpu-run.zip` and `qwen3-textbased-third-run.zip`, or a clearly identified equivalent.
2. Recompute SHA-256 locally and match any previously recorded value; record file size, timestamps where available, and source path.
3. Inspect archive members and establish 18 unique run IDs rather than assuming that 18 filenames or transcripts are 18 independent executions.
4. Reconcile every run against raw agent transcripts, tool arguments/results, initial/final state, verifier version/output, task instruction, and model/runtime configuration.
5. Reconcile the claimed 36 tool events from the source event records.
6. Preserve failed, partial, malformed, and timed-out runs. Do not infer events or effects from narrative summaries.
7. Only then create blind per-run review packets and obtain independent annotations and adjudication.

## 6. Dataset handling

Until provenance is established:
- assign no PASS, FAIL, or UNKNOWN labels to the 18 claimed runs;
- count zero of these claimed runs toward TRACE-300;
- do not include the claimed 18, 36, 1.0, or 10/18 figures in grant applications, papers, public benchmark reports, or performance summaries as verified results;
- keep any eventual recovery in a separately versioned supplementary dataset, not in the controlled-synthetic TRACE-300 schema;
- retain this correction and the preceding Git history for auditability.

The existing 18-slot CSV is only a blank administrative queue. It is not evidence that 18 source records exist.
