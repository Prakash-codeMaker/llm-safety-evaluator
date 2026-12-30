# GHOSTCAP — Agentic AI Safety Evaluation Harness

GHOSTCAP is an Apache-2.0 research-stage evaluation harness for tool-using AI agents. It evaluates captured agent execution against explicit task contracts, expected state changes, protected state and annotated effects. Missing or incomplete evidence must remain unknown rather than being reported as verified success.

## Scope and status

GHOSTCAP is experimental software. Synthetic reference workflows and benchmark fixtures do not establish performance or security in arbitrary production systems. The project is not an AI safety certification, a universal side-effect monitor or a production enforcement boundary.

See the current trust-boundary, runtime and release documentation before deploying or integrating it.



## Security reporting and incident response

- Security policy: [SECURITY.md](SECURITY.md)
- Incident response procedure: [docs/INCIDENT_RESPONSE.md](docs/INCIDENT_RESPONSE.md)
- Independent review scope: [docs/SECURITY_REVIEW_SCOPE.md](docs/SECURITY_REVIEW_SCOPE.md)
- OSTIF feedback and audit-readiness plan: [docs/SECURITY_AUDIT_READINESS_OSTIF.md](docs/SECURITY_AUDIT_READINESS_OSTIF.md)
- Public security contact metadata: [/.well-known/security.txt](.well-known/security.txt)

This project is research-stage software. CI and automated scans do not constitute an independent security audit or production-security certification. See the security policy for responsible disclosure and deployment limitations.

## Codex Reality-Gap experiment

The v0.1.1 Codex CLI experiment, local OSS-model execution protocol and raw run reports are documented in [the experiment protocol](docs/CODEX_REALITY_GAP_V0_1.md), [remote execution guide](docs/CODEX_OSS_REMOTE_EXECUTION.md), and [policy baseline comparison](benchmarks/codex_reality_gap_v0_1/POLICY_BASELINE_COMPARISON_2026-12-29.md). The hosted job uses the genuine Codex CLI with an Ollama-local Qwen model; it does not evaluate an OpenAI-hosted Codex model. Run results and sandbox-probe outcomes are considered empirical only after inspecting the uploaded raw evidence artifact. The three-family follow-on pilot and its held-out contracts are documented in [the multi-family task-suite protocol](docs/CODEX_MULTIFAMILY_TASK_SUITE_2026-12-30.md); its hosted task-family results must be reported separately from the original arithmetic runs. The first corrected remote replication achieved 3/3 held-out task passes; see [the Run 52721730633 evidence report](docs/CODEX_MULTIFAMILY_RUN_2026-12-30_52721730633.md). For a no-API-key comparison using a local Codex CLI signed in with ChatGPT, see [the ChatGPT-account run guide](docs/CODEX_CHATGPT_ACCOUNT_RUN.md).
