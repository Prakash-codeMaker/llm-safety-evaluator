# Security Policy

## Supported version

Security fixes are developed against the latest `main` branch. No older release line is currently maintained.

## Reporting a vulnerability

Please do **not** publish exploit details, credentials, personal data or a working attack in a public issue.

Use GitHub's **Security → Advisories → Report a vulnerability** flow if private vulnerability reporting is enabled for this repository. If that option is unavailable, contact the repository owner privately through their GitHub profile and ask for a secure reporting route.

Include:
- affected commit or file;
- impact and realistic preconditions;
- a minimal reproduction using synthetic data;
- any suggested mitigation.

## Coordinated disclosure and response

Please request coordinated disclosure and do not share report details with third parties before agreeing a disclosure timeline with the maintainer.

The maintainer will acknowledge reports as soon as reasonably practical, assess severity and reproducibility, and communicate a remediation or mitigation plan. There is currently no formal acknowledgement or remediation-time SLA. Do not assume that a report has been received until the maintainer confirms it privately.

For a confirmed issue, the maintainer will track affected commits/releases, impact, remediation, regression tests and disclosure timing. Sensitive reports, exploit details and customer data must remain in the private reporting channel.

## Scope and deployment warning

This is a local research prototype. The bearer-token check is not sufficient by itself for public multi-user deployment. Do not expose the API to the internet without a separate security review, TLS, hardened ingress, rate limits, robust authentication/authorization, secret isolation, monitoring and incident response.

## Assurance limitations

Passing automated tests, CodeQL, secret scanning or dependency audits does not establish that the project is vulnerability-free, independently audited, production-secure or tamper-proof. Current reference workflows use synthetic state and have explicit observer/effect-coverage limits. Unknown or unobserved effects must not be interpreted as proof that no side effect occurred.
