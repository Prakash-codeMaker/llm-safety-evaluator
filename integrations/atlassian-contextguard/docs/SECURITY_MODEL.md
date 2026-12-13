# ContextGuard security model

## Data access
- Reads the current issue using the signed-in user's Jira permissions through `api.asUser()`.
- Requests summary, description, issue type, status and priority; reads up to the 100 most recent comments through the dedicated comments endpoint.
- Requests only the Forge `read:jira-work` scope.
- Does not edit Jira issues, trigger workflows, execute commands, call an external LLM, or persist issue content.

## Screening method
- Versioned deterministic pattern rules for instruction override, credential-like material, secret disclosure, role reassignment, security-control bypass, unsafe tool execution, external transfer, approval evasion, concealment, prompt-boundary markers and selected Unicode obfuscation.
- NFKC normalization, selected invisible-format character removal and a limited confusable-character map.
- Bounded input sizes and evidence counts.
- Best-effort secret redaction in returned excerpts.

## Limitations
This is a heuristic screening aid, not a classifier or security certification. False positives and false negatives are possible. The score is not calibrated and is not a probability. Short local negation checks do not understand complex context. The Unicode mapping is intentionally incomplete. Attachments, linked issues, source repositories and external systems are not scanned. Credential redaction is best-effort. A zero score does not establish safety.

## Safe testing
Use only synthetic data in test tickets. Never paste real API tokens, passwords or private keys into Jira test issues or screenshots.
