# Codegeist 2026 — prepared submission fields

**Project title**  
ContextGuard — Evidence-first Jira Context Integrity Review

**Category**  
Apps for Software Teams

**Bonus prizes**  
- Best Agents — eligible in principle because the Forge app declares `rovo:agent` and a shared action; select only after the Rovo Agent is available and successfully invokes that action in the tenant.
- Best app with Atlassian MCP — eligible in principle because the Forge app declares `rovo:mcp`; select only after the app is installed, the site admin enables tool exposure, and a real MCP client invokes the tool successfully. Rovo MCP is in Preview and fully supported, but remains under active development and may have shorter deprecation windows. The manifest includes `app.rovo` metadata for the January 5, 2027 requirement.

**Short tagline**  
Inspect Jira issue context for suspicious instructions and exposed credentials before it reaches an AI agent.

**Short description**  
ContextGuard is a read-only Jira issue panel that screens issue summaries, descriptions and recent comments for configured prompt-injection, unsafe-instruction and credential-exposure indicators. It returns the matching rule, source location, redacted evidence and practical handling guidance. The same review action can be invoked by a Rovo agent and exposed as a Rovo MCP tool where those features are enabled.

**Problem**  
Jira tickets mix trusted workflow metadata with untrusted customer text, copied logs and comments. When AI agents consume that mixed context, hostile instructions can try to override the agent's rules, expose credentials, disable controls or trigger unsafe tool actions. Teams need an explainable, low-friction way to inspect that context before using it in agent workflows.

**Solution**  
ContextGuard reads the current Jira issue using the invoking user's permissions and applies a transparent set of deterministic patterns. The app presents the rule, evidence source, severity and recommended handling. Credential-like values are redacted from returned evidence. It is read-only and does not send issue content to an external LLM. A shared Forge action makes the same review available to the bundled Rovo agent and, where enabled, customer-created agents using Rovo MCP.

**Atlassian technology**  
Forge `jira:issuePanel`, `rovo:agent`, `action`, and `rovo:mcp` modules; Jira REST API; Forge resolver; `@forge/react` UI Kit.

**What is novel**  
The same deterministic review engine is available inside the Jira issue experience and through agent-invokable interfaces. Findings include source references and handling guidance. The scanner itself does not call an external model.

**Current maturity — update only after deployment**  
The source package includes a Jira panel, review action, Rovo Agent and MCP manifest declarations, a versioned deterministic scanner, best-effort credential-evidence redaction, bounded-input controls, selected Unicode normalization/obfuscation handling, offline regression tests and a 35-case hand-authored synthetic regression corpus. The package has not yet been deployed or installed in a Jira tenant. The app's Jira behavior, Rovo availability and MCP integration still require live validation. The scanner is heuristic and has not been independently validated. Do not present synthetic corpus label agreement as real-world performance or claim production readiness, independent review, or a security guarantee.

**Links and judge access**

- **Public source:** https://github.com/Prakash-codeMaker/llm-safety-evaluator/tree/codegeist/contextguard-atlassian-v0.3.0/integrations/atlassian-contextguard
- **Pull request / development history:** https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/27
- **Standalone browser demo:** https://contextguard-demo.vercel.app/ — clearly label this as a browser-only prototype; it is not the Forge app and does not connect to Jira.
- **Judge installation link:** pending production deployment and enabling Sharing in Atlassian Developer Console.
- **Public YouTube demo:** pending a recording of the real Forge app functioning inside Jira.
- **Judge instructions:** `docs/JUDGE_RELEASE_AND_SHARING.md` and `docs/JUDGE_SETUP.md`.
