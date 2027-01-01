# GHOSTCAP — independent effect verification for tool-using AI agents

GHOSTCAP is an Apache-2.0, research-stage Python project for evaluating tool-using agent runs against explicit task contracts and evidence from configured systems of record.

Its central rule is simple: **an agent's narration, a tool response, or a telemetry span is not by itself proof that an external effect occurred.** GHOSTCAP checks captured calls, results, state changes and independently sourced evidence. Where evidence is missing, incomplete, delayed or outside the declared observation scope, the verdict must remain **UNKNOWN** rather than being promoted to success.

## Project status

- Package: `ghostcap-eval`
- Version: `0.6.0a1` (alpha)
- License: Apache-2.0
- Runtime: Python 3.10+
- Distribution: source checkout only; not yet published to PyPI
- Intended use: local evaluation, research prototypes and bounded design-partner integrations

This is not an AI safety certification, universal side-effect monitor, hosted multi-tenant service or production enforcement boundary.

## What it currently covers

| Area | Current capability | Important boundary |
|---|---|---|
| Contract scoring | Deterministic evaluation of required tool events, arguments, results, state, protected state, causal dependencies and declared effects | Correctness depends on the authenticity and coverage of captured inputs |
| Runtime capture | Synchronous and asynchronous Python instrumentation, capture ledger and signed provenance | The host runtime must instrument the real model/tool boundary |
| Effect receipts | Keyed receipts and separately trusted observer signatures | A receipt does not defend against compromise of the trusted observer or its signing key |
| PostgreSQL | Separate-process observer for a bounded `public.orders.*` workflow | Not a general-purpose database CDC service; test harness is not host-level isolation |
| Stripe | Bounded refund evidence using webhook inbox, event/resource read-back and per-call receipt | Production-key custody and live provider staging are not demonstrated |
| AWS CloudTrail | Positive management-event evidence, signed digest-chain validation, S3 Object Lock claim anchoring and DynamoDB checkpoints | Event History completeness, source-side run finalization and negative-effect assertions are not established; live AWS managed-service acceptance is outstanding |
| Interoperability | OpenInference/OTLP import and an MCP captured-exchange parser | Telemetry and captured exchanges are inputs for correlation, not proof of side effects |

For implementation details and exact limitations, see the [GHOSTCAP v0.6 guide](ghostcap_v06/README.md), [threat model and independent security review scope](docs/SECURITY_REVIEW_SCOPE.md), and [production-readiness gates](docs/PRODUCTION_READINESS_GATES.md).

## Install from a source checkout

GHOSTCAP is not currently published to PyPI. Clone the repository and install the package locally:

```bash
git clone https://github.com/Prakash-codeMaker/llm-safety-evaluator.git
cd llm-safety-evaluator

python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
# .venv\\Scripts\\Activate.ps1

python -m pip install .
ghostcap --version
```

Optional observer dependencies are declared in `pyproject.toml`:

```bash
python -m pip install ".[capture-service]"
python -m pip install ".[postgres-observer]"
python -m pip install ".[cloudtrail-observer]"
```

Do not configure production credentials or expose the local capture API as part of a first-time evaluation. Start with synthetic fixtures and the documented trust-boundary assumptions.

## Evaluate a captured run

The command accepts a task contract, captured trace, initial state and final state:

```bash
ghostcap \\
  --contract path/to/contract.json \\
  --trace path/to/signed-trace.json \\
  --initial-state path/to/initial-state.json \\
  --final-state path/to/final-state.json \\
  --out report.json
```

The trace must be captured at the actual model/tool boundary. When a contract requires effect evidence, every relevant tool result must include a valid receipt from the configured trusted observer. A caller-controlled `effects: []` field, missing annotation or successful tool response cannot establish that no side effect occurred.

Exit codes:

- `0`: strict success under the supplied contract and evidence.
- `1`: valid invocation produced a non-passing result (including unresolved/unknown evidence).
- `2`: input or output could not be processed.

See [the v0.6 guide](ghostcap_v06/README.md) for instrumentation examples, key handling, receipt semantics, MCP parsing and capture-service configuration.

## Reproduce the tests

Use the test dependencies and run the Python test suite:

```bash
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
python -m compileall -q backend frontend evaluation ghostcap_v06 tests
```

Some integration tests use local services such as PostgreSQL, DynamoDB Local and RustFS. Read the workflow definitions before running those tests. The AWS managed-service acceptance harness is opt-in, creates persistent S3 Object Lock/DynamoDB test artifacts, and requires an explicit acknowledgement; it is not run by the ordinary offline test suite.

## Security and responsible disclosure

- [Security policy](SECURITY.md)
- [Independent review scope](docs/SECURITY_REVIEW_SCOPE.md)
- [Production-readiness gates](docs/PRODUCTION_READINESS_GATES.md)
- [Incident response procedure](docs/INCIDENT_RESPONSE.md)
- [Public security contact metadata](.well-known/security.txt)

The current alpha has **not** undergone an independent third-party security audit. Passing automated tests, CodeQL, secret scanning, dependency scanning or workflow analysis does not prove that the project is vulnerability-free or production-secure. The bearer-token check is not sufficient for public multi-user deployment. Do not expose the API to the internet without a separate security review and hardened authentication, authorization, TLS, ingress, rate limiting, secret isolation, monitoring and incident response.

## Contributing

Contributions should use synthetic data, preserve fail-closed behavior, and include reproducible tests and explicit limitations. See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

