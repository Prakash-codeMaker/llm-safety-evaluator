# 50-Point Open-Source and DevFest Readiness Audit

**Audit date:** 12 December 2026  
**Repository:** [llm-safety-evaluator](https://github.com/Prakash-codeMaker/llm-safety-evaluator)  
**Event target:** DevFest Pune, Sunday 13 December 2026

This is a status ledger, not a claim that every launch gate is finished. Checked items are visible in the repository or confirmed in GitHub Actions. Unchecked items require a human decision, local verification or GitHub administrator setting.

## A. Open-source foundations

1. [x] Make the source repository public.
2. [x] Add the Apache-2.0 licence for first-party work.
3. [x] Add a NOTICE file that separates first-party work from third-party dependencies.
4. [x] Add citation metadata in `CITATION.cff`.
5. [x] Add contributor instructions.
6. [x] Add a code of conduct.
7. [x] Add a security reporting policy.
8. [x] Add support instructions.
9. [x] Add structured issue forms and a pull-request template.
10. [x] State that dependencies retain their own licences.

## B. Repository discoverability and documentation

11. [x] Consolidate the README and add current CI/licence badges.
12. [x] Add architecture documentation.
13. [x] Add the synthetic dataset card.
14. [x] Add the evaluator card.
15. [x] Add the technical evidence ledger.
16. [x] Add the project one-pager.
17. [x] Add the showcase FAQ.
18. [x] Add the project-status roadmap.
19. [x] Add the open-source release checklist.
20. [ ] Update the GitHub About description and topics manually; the current description is legacy and topics are empty.

## C. Engineering, security and CI

21. [x] Require bearer authentication for scan/report routes.
22. [x] Bound prompt counts and prompt lengths.
23. [x] Bound report counts and record sizes.
24. [x] Pass provider keys per call rather than mutating global process environment variables.
25. [x] Keep provider/judge failures explicitly unscored.
26. [x] Add API contract tests, including authenticated PDF output.
27. [x] Add a headless Streamlit UI smoke test without provider requests.
28. [x] Run tests on Python 3.10.
29. [x] Run tests on Python 3.11.
30. [x] Run tests on Python 3.12.
31. [x] Run CodeQL; latest main run passed.
32. [x] Run Gitleaks across full Git history; latest main run passed.
33. [x] Run pip-audit; latest main run passed.
34. [x] Configure Dependabot for Python and GitHub Actions.
35. [x] Make the experiment a dry-run by default and require explicit `--run-live`.
36. [x] Limit a default one-repetition pilot to 60 planned provider calls.

## D. Research integrity

37. [x] Use a 20-case synthetic corpus.
38. [x] Preserve seeded call ordering and full/redacted/minimal paired conditions.
39. [x] Separate literal/normalised detection from semantic disclosure claims.
40. [x] Implement a blinded annotation workflow and agreement calculations.
41. [x] State that live results and completed human annotation do not yet exist.
42. [ ] Freeze corpus/prompt/protocol hashes and conduct the first budgeted live experiment.
43. [ ] Recruit two independent annotators and complete a blinded round.
44. [ ] Obtain external review of the threat model, metrics and analysis.
45. [ ] Confirm that every first-party contribution and historical file is clear for Apache-2.0 redistribution.

## E. GitHub administration and event readiness

46. [ ] Enable and verify private vulnerability reporting. The connected API did not expose a confirmed status.
47. [ ] Configure a main-branch ruleset. The GitHub rulesets API returned an empty list; main is not yet verified as protected.
48. [x] Add and validate a CycloneDX 1.6 SBOM-generation workflow; [ ] archive a version-specific SBOM artifact for the first tagged release.
49. [ ] Run the app from a clean local checkout, confirm your DevFest registration/pass, and capture a real demo recording or screenshots. CI smoke tests are not a substitute for an on-device rehearsal.
50. [ ] After the event, send only permission-based follow-ups and turn specific feedback into issues or research revisions.

## Current verdict

The repository has substantial open-source foundations, a passing automated quality/security workflow and a validated SBOM-generation workflow. It is **not yet at the tagged-release gate** because rights/provenance review, GitHub administrator settings, a clean-machine demonstration and the live research study remain outstanding. The project can be shown at DevFest as an honest engineering pilot, not as a validated privacy product.
