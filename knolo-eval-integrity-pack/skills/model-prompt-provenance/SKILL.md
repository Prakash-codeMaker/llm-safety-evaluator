# Model, prompt and environment provenance

A model alias is not a reproducible model identity. Preserve enough information to reconstruct what was evaluated without publishing secrets or private outputs.

## Record for every comparison

- provider and exact model revision returned by the provider, not only a moving `latest` alias;
- system-prompt and task-prompt digests;
- context-condition definition and version;
- decoding parameters and tool policy;
- evaluator and rubric version;
- dataset or case-set revision;
- timestamp, repetition id and run status;
- relevant SDK, gateway and evaluator versions.

## Safe handling

Hash prompt templates and synthetic fixture versions. Do not publish API keys, access tokens, private conversation content, personal identifiers or raw responses merely to make an evaluation reproducible.

If the exact model revision cannot be recovered, label the run as version-uncertain. Do not merge it with runs whose model revision is known and claim a controlled comparison.
