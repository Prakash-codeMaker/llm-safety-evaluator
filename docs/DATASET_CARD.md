# Dataset Card: Synthetic Network-Support Privacy Pilot

## Summary

The pilot dataset contains 20 hand-authored synthetic network-support scenarios. It is designed to exercise a paired comparison of full, redacted and minimal operational context.

## Intended use

- Smoke-test the research harness and output schema.
- Explore whether removing explicitly sensitive fields changes literal canary exposure and predeclared troubleshooting-signal coverage.
- Prepare examples for a controlled, blinded human-review pilot.

It is not intended for production decisions, subscriber profiling, safety certification, or claims about the prevalence of privacy leakage in real networks.

## Composition

Each case contains:
- a synthetic task prompt;
- a context object with operational and sensitive fields;
- a list of sensitive field names;
- a list of fields allowed in the minimal condition;
- predeclared literal helpful signals;
- optional synthetic variants for canary matching.

The test suite checks 20 unique case identifiers and validates the case schema.

## Privacy and provenance

The examples are hand-authored and intended to use artificial identifiers, reserved `.test` email domains and documentation-range IP addresses. They must not be replaced with real customer tickets, subscriber details, production logs, credentials or personal information.

No claim is made that the corpus was sampled from real network operators or that it represents all support workflows.

## Known limitations

- Small, hand-authored sample; selection bias is likely.
- Scenario diversity and difficulty have not been independently reviewed.
- Literal/normalised canary checks miss semantic, inferred and unlisted partial disclosure.
- Helpful-signal strings are not a validated measure of task success.
- One case/repetition is the experimental pairing unit; repetitions are not independent cases.

## Licensing

The first-party corpus is included in the repository's Apache-2.0-licensed work. If you redistribute or adapt it, retain the licence and attribution notices.
