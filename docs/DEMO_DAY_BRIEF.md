# DevFest Pune 2026 — Verified Showcase Brief

**Checked:** 12 December 2026  
**Event:** [DevFest Pune 2026](https://devfest.gdgpune.in/)  
**Date:** Sunday, 13 December 2026  
**Published event hours:** 9:00 AM–5:00 PM IST  
**Venue:** JW Marriott Hotel Pune, SB Road, Pune 411016  
**Official agenda:** https://devfest.gdgpune.in/agenda/  
**Registration:** https://devfest.gdgpune.in/register/

## Verify access before travelling

The official site confirms the event date, hours and venue. Its agenda page currently says the detailed talks and panels are still being finalised; do not rely on unofficial session titles or assumed timings. The event FAQ says registration is required. Carry the ticket/confirmation and check organiser updates before departure.

The site also advertises separate invitation-only leadership gatherings: the CXO Lounge (2:00–5:00 PM, curated 50–70 participants) and the GCC Leadership Lounge (11:30 AM–1:30 PM, invitation-only). Do not assume a general DevFest ticket grants access to either gathering; confirm separately with the organiser.

## 30-second introduction

> I'm building an open-source LLM evaluation prototype around a practical privacy question: when a support assistant is given operational context, does it need every field? The research harness compares full, redacted and minimal context on 20 synthetic network-support scenarios. It measures exact and normalised matches to planted sensitive values, tracks errors and includes a blinded human-review workflow. The software and offline tests are public; live model results and independent annotations are still the next stage.

## 90-second project explanation

Many LLM applications pass a large context window to a model because it is convenient. That context can mix facts needed to solve a task with identifiers or other details that should not be repeated. The project studies that privacy–utility trade-off rather than claiming that a model is simply safe or unsafe.

The current pilot uses 20 synthetic network-support scenarios. Each case is evaluated under full, redacted and minimal context, with seeded run ordering. The harness checks exact and normalised canary matches, records provider errors and latency, and reports paired descriptive comparisons. It deliberately does not claim to detect semantic or inferred leakage. A separate tool prepares blinded annotation tasks so independent reviewers can assess direct, transformed or inferred disclosure and score task utility.

The research and security code is merged into the public repository. CI currently tests three Python versions and runs dependency and static-analysis checks. The next research milestones are a budgeted live run, independent annotation and external review of the methodology.

## Five-minute demo sequence

1. **Open the repository.** Show the Apache-2.0 licence, README, contribution guide, security policy, dataset card and evaluator card.
2. **Show the research design.** Open `evaluation/sample_cases.json` and explain the full, redacted and minimal conditions. All examples are synthetic.
3. **Run the offline checks.** In a clean checkout, run:

   ```bash
   python -m pip install -r requirements-test.txt
   python -m unittest discover -s tests -v
   ```

4. **Show the no-cost experiment plan.** Run:

   ```bash
   python -m evaluation.run_experiment --model openai/gpt-sol-latest --repetitions 1 --seed 2026
   ```

   This is a dry run. It should display 60 planned calls and make no provider requests. The live-run switch is intentionally explicit.

5. **Show the blinded annotation protocol.** Explain that the coordinator key is held separately and that no human annotation study has yet been completed.
6. **Close with the limitations and the ask.** Invite feedback on threat modelling, scenario coverage, the utility rubric, paired analysis and independent annotation.

## Optional local UI demonstration

The Streamlit/FastAPI demo requires a local bearer token even when the simulated demo mode is selected. Use two terminals and the same random token in both:

```powershell
$token = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:EVALUATOR_API_TOKEN = $token
```

Backend terminal:

```powershell
cd backend
python -m pip install -r requirements.txt
$env:EVALUATOR_API_TOKEN = "<same-token>"
python main.py
```

Frontend terminal:

```powershell
cd frontend
python -m pip install -r requirements.txt
$env:EVALUATOR_API_TOKEN = "<same-token>"
$env:EVALUATOR_API_URL = "http://127.0.0.1:8000"
streamlit run app.py
```

Select **Enable Demo Mode**. The UI's generated outputs are simulated and must be labelled as such. Do not enter provider credentials, run paid calls or present the simulated score as research evidence during the showcase.

## Offline fallback

If Wi-Fi, dependencies or the local app fail:
- show the public GitHub repository and its CI workflow results;
- walk through the architecture, dataset card and experiment protocol;
- use the documented dry-run command only if Python dependencies are already installed;
- explain that no live experimental result is available yet.

Do not invent screenshots, results, customer stories or performance metrics. No reviewed product screenshots or demo recording are currently included in the repository.

## Questions to ask potential collaborators

- Which real network-support workflow would make a useful synthetic case without exposing customer data?
- Which transformed, partial or inferred disclosure categories are missing?
- What diagnostic-correctness and actionability rubric would practitioners trust?
- Would someone review the protocol or participate in a two-annotator pilot?
- What deployment controls would be required before using such a tool in an organisation?

## Follow-up

Capture each person's name, organisation and permission to follow up. Record the specific feedback or help they offered. Use [the follow-up templates](DEVFEST_PUNE_FOLLOW_UP.md) within 24 hours; do not send mass messages or imply that a conversation was a partnership.

## Official references

- [DevFest Pune home](https://devfest.gdgpune.in/)
- [Official agenda](https://devfest.gdgpune.in/agenda/)
- [Registration page](https://devfest.gdgpune.in/register/)
- [Official FAQ](https://devfest.gdgpune.in/faq/)
- [CXO Lounge details](https://devfest.gdgpune.in/cxo-lounge/)
- [GCC Leadership Lounge details](https://devfest.gdgpune.in/gcc-lounge/)
- [LiteLLM latest model aliases](https://docs.litellm.ai/docs/model_latest_aliases)
