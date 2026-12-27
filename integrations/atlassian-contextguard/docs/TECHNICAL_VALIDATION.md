# ContextGuard v0.3.0 — technical validation

## Checks reported for the local v0.3.0 package

- Node.js test runner: v22.16.0; deployment manifest targets Node.js 26.x.
- Syntax checks passed for backend JavaScript source.
- Frontend JSX parsing check passed in the local package.
- `npm test`: 56 tests passed, 0 failed.
- `npm run benchmark`: completed on 35 hand-authored synthetic examples.
- `npm run demo`: rendered two synthetic Jira-style issue examples locally without Jira credentials.

## Synthetic benchmark

The hand-authored corpus yielded TP=23, FP=0, FN=0, TN=362 against its own fixture labels (synthetic-label precision/recall/F1 each 100%). These figures describe only agreement with the hand-written expected labels. They are not real-world performance estimates, not independent validation, and not evidence of production security.

## Deployment validation still outstanding

- Forge CLI lint against the registered app and current manifest.
- Deployment to a development environment in the target Atlassian tenant.
- Installation into `context-king.atlassian.net`.
- Live issue-panel, Jira permission, comments endpoint and error-path checks.
- Rovo Agent and Rovo MCP integration checks.
- Independent security review and user evaluation.

Do not mark a check as complete until the corresponding command or live service has produced evidence.
