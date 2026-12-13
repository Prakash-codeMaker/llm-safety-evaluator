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
- [ ] Verify Rovo MCP Preview availability, admin enablement and a real tool invocation before claiming bonus eligibility

## Competition submission
- [ ] Confirm final Codegeist rules, categories and deadline in Devpost
- [ ] Record demo from the live tenant
- [ ] Publish public source and README
- [ ] Submit Devpost entry and confirm receipt

Do not mark a task complete without evidence from the relevant service.
