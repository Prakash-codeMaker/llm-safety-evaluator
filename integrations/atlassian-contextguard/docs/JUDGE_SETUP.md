# Judge setup

## Standalone demo
A separate browser-only prototype is deployed at https://contextguard-demo.vercel.app/. It is not the Forge app, is not connected to Jira and cannot read live Jira data.

## Jira app
The Forge app is intended for the development site `context-king.atlassian.net`. After registration, development deployment and installation, open an issue in project `KAN` and open the ContextGuard issue panel.

## Rovo and MCP
The app includes a Rovo Agent and exposes the same read-only Forge action through Rovo MCP. Availability is tenant- and configuration-dependent. Do not claim the MCP bonus until the site admin has enabled the tool and it has been tested in a real client.

## Synthetic data
Use the two synthetic examples in `examples/demo-issues.json` to create demo tickets. Do not use real customer records, credentials or private production content.
