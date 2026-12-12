# Contributing

Thank you for considering a contribution to LLM Safety Evaluator.

## Before opening a change

1. Search existing issues and pull requests for related work.
2. For substantial changes, open an issue first so the scope and evaluation criteria are clear.
3. Keep changes focused and explain the problem they solve.
4. Never include real customer records, subscriber identifiers, credentials, production logs, or other personal data in examples or tests. Use synthetic fixtures only.

## Local setup

Use Python 3.10 or later.

```bash
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
python -m compileall -q backend frontend evaluation tests
```

The privacy experiment defaults to a dry-run plan. Do not add `--run-live` in CI or tests. Live provider requests incur external API costs and must never run automatically in pull requests.

## Research and measurement requirements

- Preserve the paired-by-case design when changing the experiment.
- Keep provider errors separate from successful observations; never count a failed call as safe.
- Clearly identify literal/normalised matching and lexical utility as proxies, not semantic measures.
- Update the protocol, dataset card and tests when changing the corpus or metrics.
- Do not claim privacy improvements, benchmark status or model rankings without completed, reproducible evidence.

## Pull requests

Include:
- the problem and proposed change;
- files or interfaces affected;
- tests run and their results;
- security, privacy and cost implications;
- documentation updates and any limitations.

By submitting a contribution intentionally for inclusion, you agree that it is offered under the repository's Apache-2.0 licence, unless you explicitly state otherwise in writing.
