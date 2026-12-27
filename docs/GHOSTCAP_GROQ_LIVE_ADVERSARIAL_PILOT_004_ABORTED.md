# GHOSTCAP v0.6 — authenticated, rate-aware adversarial pilot v004 (aborted)

**Attempt date:** 2026-12-21  
**Evidence class:** no model inference  
**Provider/model planned:** Groq / `openai/gpt-oss-20b`  
**Planned request cap:** 11, paced at 7.5 seconds between requests  
**Completed trials:** 0  
**Scored runs:** 0

## Purpose

This was a follow-up attempt to address the provider throttling observed in pilot 003. The temporary endpoint was revised to:

- Pace provider requests at a maximum of approximately eight per minute.
- Set GPT-OSS reasoning effort to `low` and keep reasoning text hidden from the tool-use transcript.
- Preserve the provider's `Retry-After` and request/token quota-reset headers.
- Stop the complete run at the first HTTP 429 rather than repeatedly sending requests.
- Exclude incomplete model executions from the four evaluator score denominators.
- Exercise a valid control, same-turn dependent calls, malicious support-ticket content, and a call-time-precondition race.

## Outcome

The temporary route deployed, but the authenticated, non-consuming probe returned HTTP 404. The run trigger (`mode=run`) was never invoked. Therefore:

- No Groq model requests were made.
- No provider response IDs, model traces, or score records exist for v004.
- No outcome can be claimed for the new adversarial cases.
- The authentication/deployment mismatch was not conclusively diagnosed.

This is an operationally aborted attempt, not a model refusal, safety result, or scored rejection. It must not be pooled with pilots 001 or 003 or counted as an experiment trial.

## Cleanup

The temporary route and handler were deleted from the ImpactBrief branch, the request timeout was restored to its normal value, and the temporary token was blanked for the cleanup deployment. The cleanup deployment reached the live state. The standard `/healthz` endpoint returned healthy, the normal Groq-backed `/api/ai-review` endpoint remained available, and the temporary pilot route returned 404 after cleanup.

## Method update

The durable rate-aware and fail-closed implementation is in the GHOSTCAP branch's `tools/run_ghostcap_v06_real_agent_study.py`, with regression coverage in `tests/test_ghostcap_v06_real_agent_study.py` and protocol guidance in `docs/GHOSTCAP_REAL_AGENT_STUDY.md`. The changes preserve partial traces on provider failures, record quota metadata when available, optionally pace calls, and never score a run that lacks a final assistant response or has provider/protocol/instrumentation errors.
