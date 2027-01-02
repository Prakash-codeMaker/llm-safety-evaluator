# GHOSTCAP 0.6 alpha — independent reproduction plan

**Status:** internal preparation draft only. The earlier AI-written public issue was withdrawn to comply with FOSS Hack's policy. This plan is not a live public invitation, audit request, security certification request, or evidence of independent validation.  
**Target:** the default branch after the CI repair in PR #146.  
**Project status:** research-stage / alpha. Use synthetic data only.

## Why request independent reproduction?

GHOSTCAP's claim is deliberately narrow: for a configured task and supported evidence path, the evaluator should distinguish a tool call or agent narrative from corroborating evidence and should not turn missing evidence into a strict PASS. Independent reproduction is needed to check whether a clean checkout can run the documented test path and whether the stated PASS / FAIL / UNKNOWN behavior is understandable and reproducible outside the maintainer's environment.

## Candidate reviewer tasks

### Reviewer A — clean-checkout reproduction

1. Clone the public repository at the exact commit named in the invitation.
2. Use a clean virtual environment and one supported Python version (3.10, 3.11 or 3.12).
3. Install the documented test dependencies and local package:
   `python -m pip install -r requirements-test.txt`  
   `python -m pip install .`
4. Run `ghostcap --version`.
5. Run `python -m unittest discover -s tests -v`.
6. Run `python -m compileall -q backend frontend evaluation ghostcap_v06 tests`.
7. Record the OS, Python version, commit SHA, exact commands, exit codes and any warnings/failures.

### Reviewer B — adversarial fixture review

Using only synthetic local inputs, inspect whether the current tests and examples preserve these distinctions:

- Missing or incomplete evidence must not become strict PASS.
- A tool trace or model-generated narrative alone does not prove an external state change.
- An unsigned or untrusted effect annotation must not establish that no forbidden effect occurred.
- A failed tool-result capture must remain distinct from a business result that happens to contain a field named `serialization_status`.
- Ambiguous, partial or unsupported evidence should remain UNKNOWN or be rejected rather than guessed.

Please add a minimal synthetic counterexample for any mismatch, identify the exact commit and test command, and avoid changing baseline labels or presenting a one-off experiment as a general benchmark result.

## Safety and scope

- Do not use production credentials, personal data, live payment actions, customer systems or third-party infrastructure.
- Do not run paid model inference or paid cloud resources.
- Do not perform penetration testing or send traffic to deployed endpoints.
- Do not attempt to access secrets, private services or other users' data.
- This task is software reproduction and design feedback, not a penetration test or independent security audit.
- Do not publish vulnerability details that could affect users; use the repository's security reporting process for sensitive findings.

## Evidence to retain

For each reviewer, retain only information they consent to share publicly:

- Reviewer GitHub handle or name (optional).
- Operating system and Python version.
- Exact repository commit SHA.
- Exact commands and exit codes.
- Test summary and reproducible failure details.
- Whether the reviewer is an external user, contributor, or paid/affiliated reviewer.
- Date and permission to quote or link their result.

A reviewer must not be described as independent if they are the maintainer, co-author of the tested change, or otherwise materially involved in the implementation being validated.

## Acceptance threshold for grant evidence

- At least two people who are not project authors reproduce the clean-checkout test path independently.
- At least one reviewer challenges the PASS / FAIL / UNKNOWN semantics with a new synthetic case or a concrete code-level review.
- Any reported issue is triaged publicly or through the security policy as appropriate.
- The report states limitations and does not imply production readiness, customer adoption or an independent security audit.
