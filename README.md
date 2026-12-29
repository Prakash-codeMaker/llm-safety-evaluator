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


## External validation and novelty audit

The next research step is a post-hoc, independently reproducible audit over selected public TraceTrial-Bench execution archives. The project explicitly acknowledges overlap with TraceTrial's O1 hook-audit and G2 guardrail-consistency tasks, as well as Sauron's evidence-first verifier. See [the external validation and novelty audit](docs/EXTERNAL_VALIDATION_AND_NOVELTY_AUDIT.md). No TraceTrial traces have yet been adapted or rescored by GHOSTCAP.
