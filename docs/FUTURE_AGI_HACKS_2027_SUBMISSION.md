# Future AGI Hacks 2027 — GHOSTCAP submission workspace

**Participant:** Prakash Chand Jain (solo)  
**Track:** Open Innovation  
**Existing codebase:** Prakash-codeMaker/GHOSTCAP-Core  
**Working branch:** hackathons/future-agi-hacks-2027  
**Status:** preparation branch in the private core repository; not registered or submitted yet.

## 1. Project title

**GHOSTCAP — Evidence-Checked Execution for Tool-Using AI Agents**

## 2. Application summary

AI agents increasingly use tools to change business state. A confident completion message does not establish that an agent selected the correct record, supplied the correct arguments, observed required results, performed an action only once, or left unrelated state unchanged.

GHOSTCAP is an execution-evidence evaluator for tool-using agents. It compares captured tool-call and tool-result events, model-visible result provenance, call-time state snapshots, declared side effects and terminal state against an explicit task contract.

For this hackathon, the agent will process one refund request against a fully synthetic in-memory order sandbox. Future AGI Observe will trace the live model calls and custom tool/evaluation spans. GHOSTCAP will independently score the captured tool execution against the refund contract. This creates two complementary views: model/agent observability through Future AGI and deterministic workflow correctness checks through GHOSTCAP.

## 3. Why Open Innovation

The proposal is a reusable verification layer rather than a standalone chatbot or a single customer-support workflow. The refund agent is the concrete demonstration environment. The core contribution is the contract-and-evidence model that can later be adapted to order updates, CRM changes, scheduling, inventory and other tool-using workflows.

## 4. What will be demonstrated

1. A model-driven agent receives a synthetic refund request.
2. The agent must look up the order and inspect the returned customer, status and total.
3. It may issue one refund only, using the exact verified amount.
4. Future AGI Observe captures the model call and nested agent/tool/evaluation spans.
5. GHOSTCAP scores the actual captured calls and results against the contract.
6. The local report stores the score vector, trace digest, initial/final synthetic state and evidence limitations.

The existing deterministic refund demo already covers six labelled synthetic cases: valid refund, wrong customer, over-refund, lookup result not exposed, duplicate refund and forbidden unrelated cancellation. The new live agent path is intentionally a separate test: it uses a model but only synthetic tools.

## 5. Future AGI integration

The hackathon runner uses Future AGI traceAI as required by the event:
- register with ProjectType.OBSERVE to connect the run to an Observe project.
- OpenAIInstrumentor captures the live model calls.
- FITracer creates an agent span, custom tool spans and a contract-evaluation span.
- force_flush requests export of completed spans before the process exits.

Required environment variables: FI_API_KEY, FI_SECRET_KEY, and OPENAI_API_KEY. Keys must be created in Future AGI Dashboard → Build → Keys and kept in the local environment or a secrets manager. Never commit keys, trace credentials or real customer content.

## 6. Run instructions

Install the project and optional hackathon dependencies:

    python -m pip install .
    python -m pip install -r requirements-futureagi.txt

Run tests and existing deterministic refund scenarios:

    python -m unittest discover -s tests -p 'test_futureagi_hackathon_agent.py' -v
    python tools/run_ghostcap_v06_order_refund_demo.py --output-dir artifacts/ghostcap_refund_synthetic

Inspect the live-run plan without sending requests:

    python tools/run_futureagi_ghostcap_agent.py

After setting all three environment variables and reviewing provider spend limits, run one synthetic live-agent task:

    python tools/run_futureagi_ghostcap_agent.py --run-live --model gpt-4o-mini --max-turns 4 --max-model-calls 4

The live runner is capped at four model requests by default. It does not use a payment API or real order database. The model run is not a pass unless the final response exists and GHOSTCAP reports strict success.

## 7. Evaluation plan

Record, rather than pre-claim, the following:
- Whether the model completes the required lookup-before-refund workflow.
- Whether tool arguments match the contract.
- Whether the lookup result is actually exposed before the refund call.
- Whether the refund occurs once and for the verified amount.
- Whether protected/unrelated state remains unchanged.
- Whether effects are annotated and the evidence trace is structurally valid.
- Whether Future AGI shows model, agent, tool and evaluator spans for the same run.

The existing deterministic tests are not live-model results. One or a few live model runs are a demonstration, not a statistically representative benchmark. For stronger evidence, run a predeclared scenario suite with repeated trials and separately report false accepts, false rejects, unscored provider errors and missing evidence.

## 8. Current maturity and limitations

GHOSTCAP v0.6 is an alpha/experimental reference implementation. It is not independently validated or commercially deployed. The current runtime adapters require the host agent to supply authentic execution-boundary hooks and to identify which tool results were actually included in model context. The scorer cannot prove effects that the instrumentation never captured and does not prevent an agent from making an incorrect external action.

The hackathon refund sandbox is synthetic and in-memory. No funds move, no payment provider is called, and no customer data is used. Future AGI telemetry is observability evidence; it is not a substitute for GHOSTCAP's task-contract assertions or for trustworthy state instrumentation.

## 9. Submission assets checklist

- [ ] Solo registration completed on Spaces.
- [ ] Open Innovation track selected.
- [ ] Future AGI Observe project created and one trace visibly confirmed.
- [ ] Live synthetic refund run completed with a saved local report.
- [ ] Existing deterministic six-scenario demo rerun and output retained.
- [ ] Test suite and clean install checks pass on the submitted commit.
- [ ] 2–3 minute demo recorded; show the model trace, tool calls, GHOSTCAP score vector and one negative scenario.
- [ ] Submission links and repository visibility/access confirmed in the Spaces dashboard.
- [ ] Final submission reviewed before clicking submit.

## 10. Repository visibility and confidentiality

The existing GHOSTCAP-Core repository is private and contains internal commercial-readiness and design-partner material. Keep it private. Do not switch its visibility or expose internal files solely for a competition. This branch is a preparation workspace inside the private repository.

The official event page confirms solo participation and the requirement to use Future AGI to evaluate, guard or observe the agent. Its public page directs participants to submit from their Spaces dashboard; the participant guide should be checked in the registration/dashboard flow for the exact project-link visibility requirements. If a public code link is required, prepare a separate sanitized public competition repository containing only the reviewed demo, tests, synthetic fixtures and public-facing documentation.

## 11. Official schedule

- Registration closes: 31 December 2026, 11:59 PM IST.
- Project submission closes: 7 January 2027, 11:59 PM IST.
- Round 1 mentoring/elimination: 9–10 January 2027.
- Final judging: 16 January 2027.

Official event page: https://spaces.geekroom.co.in/hackathons/future-agi-hacks  
Future AGI first-trace guide: https://docs.futureagi.com/docs/get-started/send-your-first-trace/  
Future AGI manual spans guide: https://docs.futureagi.com/docs/cookbook/quickstart/manual-tracing/
