# ContextGuard demo plan (target: 3:30–4:15)

1. **Problem (20 sec):** Explain that Jira issues can mix ordinary data with hostile instructions in customer text, logs and comments.
2. **Jira panel (45 sec):** Open the ContextGuard panel on a synthetic Jira issue. Show the issue key, heuristic risk index, findings and scanned sources.
3. **Evidence (60 sec):** Show the rule, source field, redacted excerpt, severity, occurrence count and recommended handling. Show Unicode obfuscation only with a synthetic issue.
4. **Benign example (30 sec):** Show that no configured indicators were detected. State that this does not prove safety.
5. **Rovo action (45 sec):** Ask ContextGuard Reviewer to assess the current issue and show that it invokes the same read-only action.
6. **MCP track (30 sec):** Show the exposed MCP tool only if it is enabled in the tenant and verified live.
7. **Privacy and limits (25 sec):** Explain user-permission-based Jira reads, no external model call, no persistence of issue content, the synthetic nature of the tests, and unscanned fields.

Do not record real customer information, credentials, or private issue content.
