# Release checklist

## Source and offline checks
- [x] Forge manifest and source package prepared
- [x] Unit and synthetic regression tests included
- [x] Synthetic benchmark explicitly labelled as non-real-world
- [ ] Run Forge CLI lint against the registered app ID and current CLI
- [ ] Run an independent code and security review

## Tenant installation
- [ ] Register Forge app ID
- [ ] Deploy to development environment
- [ ] Install into `context-king.atlassian.net`
- [ ] Verify issue panel on an issue in project `KAN`
- [ ] Test comment retrieval limits and permission-denied paths
- [ ] Verify Rovo Agent availability and behaviour
- [ ] Verify Rovo MCP Preview availability, admin enablement, consent and a real tool invocation before claiming bonus eligibility
- [ ] Deploy the verified app to production
- [ ] Enable Sharing in Developer Console and copy the Jira installation link
- [ ] Test the judge installation link with a separate site admin

## Competition submission
- [ ] Confirm final Codegeist rules, categories and deadline in Devpost
- [ ] Record a live Jira demo under five minutes
- [ ] Upload the video publicly to YouTube and add its URL
- [ ] Publish public source and README
- [ ] Submit Devpost entry and confirm receipt

Do not mark a task complete without evidence from the relevant service.
