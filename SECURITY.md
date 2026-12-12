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

Please allow time for investigation and coordinated disclosure. There is currently no formal response-time SLA.

## Scope and deployment warning

This is a local research prototype. The bearer-token check is not sufficient by itself for public multi-user deployment. Do not expose the API to the internet without a separate security review, TLS, hardened ingress, rate limits, robust authentication/authorization, secret isolation, monitoring and incident response.
