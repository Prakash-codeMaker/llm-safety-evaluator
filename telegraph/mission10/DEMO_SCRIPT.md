# GHOSTCAP Mission 10 — 3-minute demo script

**Target length:** 3:00–3:30  
**Track:** Miners / Providers  
**Mission:** Model Economy  
**Intent:** `TASK_EXECUTION_QUALITY_GENERAL`  
**Live service:** https://ghostcap-verified-execution.onrender.com  
**Repository:** https://github.com/Prakash-codeMaker/llm-safety-evaluator

This script is a recording plan, not a claim that a demo video has already been recorded.

## 0:00–0:20 — The problem

**Show:** GHOSTCAP title, repository, and the live Render health page.

**Say:**  
“GHOSTCAP is a general task-result quality evaluator. It tries to distinguish an answer that merely looks plausible from one that actually meets the task, preserves constraints, and has evidence for claimed execution. It exposes Telegraph's canonical `TASK_EXECUTION_QUALITY_GENERAL` Intent through a hosted endpoint.”

**On-screen proof:**  
`GET https://ghostcap-verified-execution.onrender.com/health`

Do not claim that the miner is registered or active on Telegraph at this point.

## 0:20–1:15 — Three-layer evaluation

**Show:** The repository files `telegraph/mission10_task_quality.py`, `telegraph/mission10_general_judge.py`, and `telegraph/mission10_ghostcap_miner.py`.

**Say:**  
“The evaluator uses three layers. First, deterministic checks handle exact outputs, arithmetic, counts, JSON constraints, order and simple transforms. Second, unresolved open-ended tasks use two distinct LLM judges; a model-judged pass or fail requires agreement and confidence of at least 0.80 from both. Third, structured GHOSTCAP v0.6 traces verify tool arguments, results, preconditions, causal order, observations, goal state, protected state and annotated side effects.”

**Show:** The test commands:
```bash
python -m unittest discover -s tests -p 'test_mission10_task_quality.py' -v
python -m unittest discover -s tests -p 'test_mission10_general_judge.py' -v
python -m unittest discover -s tests -p 'test_mission10_ghostcap_miner.py' -v
```

## 1:15–2:05 — Representative outcomes

**Show:** The CI run and downloaded artifact with runtime reports.

Use the recorded cases, not fabricated live outputs:
- Structured trace pass: `satisfies`, 10/10.
- Structured trace violation: `fails`, 0/10.
- Exact-output pass: `satisfies`, 10/10.
- Incorrect arithmetic: `fails`, 0/10.
- Missing factual/execution evidence: `partially_satisfies` / `NOT_VERIFIED`.

**Say:**  
“GHOSTCAP does not treat an unsupported claim as proof. Model-only judgments are capped at 8.5/10 and explicitly labelled as judgments; a fully instrumented strict trace pass can reach 10/10.”

## 2:05–2:35 — Reliability, safety and economics

**Show:** The immutable miner YAML and latest CI workflow.

**Say:**  
“The manifest serves one canonical Intent, accepts task and result strings up to 4,500 characters each, requests at most 0.1 times per second and declares a free-tier daily allowance of 30 evaluations. The hosted judge is configured through private environment variables; no credentials are committed in the repository. The implementation returns an unverified partial result when the two judges disagree, the provider fails or evidence is missing.”

Mention the known limitations: third-party model judges can be wrong, Render Free may cold-start, and synthetic fixtures are not an independent human-labelled benchmark.

## 2:35–3:10 — Telegraph integration status

**Show:** The official Telegraph MCP free discovery proof and the registration preflight report.

**Say:**  
“The official Telegraph MCP server has been launched over stdio in CI. We have verified free Intent discovery, the miner catalogue, the `telegraph_ask` tool schema, our public endpoint contract, and the Sepolia contract parameters. An account-backed, manually dispatched MCP evidence workflow is prepared with a $0.01 cap, using an Anjoman API key rather than a local blockchain wallet.”

**Required honesty statement:**  
“At the time of this recording, GHOSTCAP has not been registered as a Telegraph Miner, and a paid request routed specifically to GHOSTCAP has not yet been recorded. Miner registration still requires the owner's EIP-712 signature and test-USDC bond. We do not claim network earnings, miner activation, ranked routing or superiority over existing providers.”

## 3:10–3:25 — Close

**Say:**  
“GHOSTCAP's value is the evidence-aware evaluation path: deterministic correctness where possible, conservative semantic judging where necessary, and strict trace verification when real tool execution is involved. The implementation, CI evidence and registration package are public in this repository.”

## Recording checklist

- [ ] Capture the live health response.
- [ ] Capture a synthetic pass and failure through the live `POST /evaluate` endpoint.
- [ ] Show missing-evidence abstention.
- [ ] Show the 3-layer design and YAML limits.
- [ ] Show the latest green GitHub Actions run and artifact.
- [ ] Show free Telegraph MCP discovery and clearly label it as free discovery only.
- [ ] Once account-backed MCP evidence exists, add the paid request result/receipt and update the integration segment.
- [ ] Once Miner registration and activation exist, record a routed request that specifically names GHOSTCAP and its delivery receipt.
- [ ] Keep the recording between 2 and 5 minutes. Do not show API keys, private keys, wallet recovery phrases, or private account data.
