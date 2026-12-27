# GHOSTCAP — Security incident response procedure

Status: maintainer procedure for a research-stage open-source project. This is not a staffed 24/7 security operations service and does not establish an external response SLA.

## 1. Scope

Use this procedure for suspected compromise or security impact involving:
- GitHub repository, Actions workflows, release artifacts, dependencies or maintainer account;
- deployment services, API credentials, CI secrets or customer-provided configuration;
- Ed25519 signing keys, public-key trust pins, bearer tokens or signed audit records;
- SQLite journals, signed checkpoints, evidence export and verification;
- possible malicious code, dependency substitution, data exposure, or unauthorized operations.

## 2. Triage and severity

For every report, create a private record with:
- report ID and date received;
- reporter contact and confidentiality request;
- affected component, version and commit;
- realistic preconditions, impact and affected users;
- evidence/reproduction, keeping secrets and personal data out of the record where possible;
- severity rationale, status, owner and next review action.

Prioritize according to exploitability, privileges required, confidentiality/integrity/availability impact, exposure, and whether customer data or signing keys are involved. Treat suspected private-key or maintainer-account compromise as urgent.

## 3. Containment

Depending on the affected boundary:
- revoke exposed API keys, deploy tokens, bearer tokens and GitHub credentials;
- disable or pause affected workflows/deployments;
- rotate Ed25519 signing keys and independently update trusted public-key fingerprints/pins;
- quarantine affected releases, package versions or commits;
- preserve logs, signed checkpoints and forensic copies before destructive changes where safe;
- notify affected users or downstream projects when there is credible impact.

Never paste secrets, private reports or raw customer traces into public GitHub issues or CI logs.

## 4. Investigation

- Reproduce with synthetic data in an isolated environment.
- Identify root cause, attack path, required privileges and affected revisions.
- Determine whether evidence could have been forged, omitted, replayed, truncated or incorrectly treated as complete.
- Separate confirmed facts from hypotheses and unknowns.
- Record commands, tool versions, commit hashes and relevant log hashes.

## 5. Remediation and verification

- Prepare a minimal fix and a regression test that fails before the fix.
- Review changes through a pull request; require an additional reviewer for security-sensitive changes when available.
- Run relevant unit, integration, fuzz/property, dependency and static-analysis workflows.
- Validate affected releases and downstream integration instructions.
- Rotate secrets/keys and invalidate compromised trust material where required.
- Do not close the incident solely because the patch merged; record the verification result and any residual risk.

## 6. Communication and disclosure

- Acknowledge receipt privately when the maintainer has confirmed the report.
- Agree on a coordinated disclosure date with the reporter.
- Share status and remediation information with affected users or downstream maintainers as appropriate.
- Publish an advisory only after coordinated disclosure and mitigation are ready.
- Credit the reporter when they consent.
- Do not promise a fixed SLA until project staffing and response coverage support it.

## 7. Closure and post-incident review

Close only when the affected scope is known, remediation has been verified, required key/credential rotation is complete, affected parties have been informed, and residual risks are documented.

Record lessons learned, follow-up controls, regression tests, and whether the threat model or deployment guidance needs revision.
