# Judge-ready release and sharing guide

This guide is the final path from the verified development app to a judge-installable submission. Do not mark a step complete until it is confirmed in Atlassian.

## 1. Development verification first

From the `integrations/atlassian-contextguard` directory, run the Windows quickstart and install only in the development environment:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\quickstart-windows.ps1
```

The script asks for Atlassian authentication locally, registers the app ID if the placeholder remains, runs authenticated Forge lint, deploys to development and installs to `context-king.atlassian.net` / Jira. It is safe to stop before deployment if any check fails.

Verify all of the following on a synthetic issue in project `KAN`:
- The ContextGuard issue panel opens and renders.
- The summary, ADF description and recent comments are read using the invoking user's Jira permissions.
- A synthetic prompt-injection example produces an explainable finding with its source and redacted evidence.
- A benign example produces no configured indicator finding; do not describe this as proof of safety.
- Permission-denied, empty and oversized input paths behave as expected.
- The Rovo Agent invokes the shared read-only action and does not modify the issue.
- If claiming the MCP bonus, a real MCP client can discover and call the exposed tool.

## 2. Deploy the verified version to production

Only after development testing passes:

```bash
forge lint
forge deploy --environment production
```

Production deployment uploads the app to Forge; it does not by itself create a public judge installation link.

## 3. Create the judge installation link

1. Open the Atlassian Developer Console and select the registered ContextGuard app.
2. Open **Distribution** and edit **Distribution controls**.
3. Select **Sharing** (not **Sharing within organization**) so judges outside the owner's organization can install it.
4. Select Jira as the product where the app can be installed. Do not select products the app does not support.
5. Save the distribution settings and copy the generated installation link.
6. Test the link in a separate Atlassian account/site if possible. The person installing must be a site admin.

The app has no license declared in the manifest, so the normal installation-link sharing path should be available after production deployment and sharing is enabled.

## 4. Optional MCP bonus verification

Rovo MCP is in Preview and fully supported, but remains under active development and may be subject to shorter deprecation windows.

After the app is installed:
1. First test the tool as a custom-agent capability in Rovo Studio; the `rovo:mcp` module exposes the configured action to custom agents.
2. For a third-party MCP client, external exposure is disabled by default. A site or org admin opens Atlassian Administration → Apps → Sites → the target site → Connected apps, selects ContextGuard, opens app details and enables the desired MCP tool.
3. Connect a compatible client to `https://mcp.atlassian.com/forge/<appId>` and complete the OAuth 2.1 consent flow.
4. Only select the Codegeist Atlassian MCP bonus after the actual tool has been discovered and successfully invoked in the chosen judging flow.

The current ContextGuard function reads Jira with `api.asUser()`. Atlassian documents that external MCP `asUser()` calls may fail unless the invoking user already has an app consent entry in Connected apps. Test with the exact judge/client flow. Do not silently switch to `asApp()`: that changes the authorization model and requires a deliberate security review.

The manifest already has `app.rovo` metadata, required by Atlassian for apps with `rovo:mcp` beginning January 5, 2027.

## 5. Submission package

**Deadline:** Tuesday, December 22, 2026 at 12:00 PM Pacific Time (Wednesday, December 23, 2026 at 1:30 AM India Standard Time). Submit before the deadline; do not rely on the final minutes.

The Codegeist rules require:
- A public YouTube demo video shorter than five minutes, showing the real app functioning on Jira.
- A judge installation link.
- Full setup instructions, including any app/agent integrations and admin configuration.
- A clear feature description and explanation of the Forge and Atlassian APIs used.
- Category and any bonus-prize selections with the associated write-up.

Use synthetic Jira issues only. Do not record real customer data, credentials or private issue content. Do not use copyrighted music or third-party trademarks without permission.

Recommended category: **Apps for Software Teams**. It directly matches issue triage and context-risk review for engineering workflows.

## 6. Current status at time of writing

The source branch and standalone browser demo are published. On commit `cb2115189ca93fb6f54bdc7fd6a3f7eb5f11d72a`, GitHub Tests, CodeQL, ContextGuard Forge checks and the secret scan all passed. The Windows quickstart and CI label were corrected to distinguish the local Node.js 24 CLI requirement from the app's Node.js 26 runtime. The Forge app has not yet been registered, deployed, installed, or tested in the Jira tenant; no judge installation link or live Rovo/MCP result exists yet. Do not submit those as completed.
