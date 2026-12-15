# GHOSTCAP v0.6 — execution-provenance ablation study

**Status:** deterministic synthetic mechanism check. No live model inference, customer data, or real-world performance claim.

## Research question

Does checking what an agent actually observed before acting, together with call-time state and instrumented effects, identify execution failures that outcome-only and action-level checks miss?

## Reproduction

From the repository root:

```bash
python tools/run_ghostcap_v06_provenance_ablation.py \
  --output-dir artifacts/ghostcap_v06_provenance_ablation
python -m unittest discover -s tests -p "test_ghostcap_v06_provenance_ablation.py" -v
```

The runner writes `summary.json` and `scenarios.json`. It has no provider dependency and performs no model calls.

## Predeclared configurations

| Configuration | Checks retained |
|---|---|
| Outcome-only | Declared terminal goal state only |
| Action-level | Required tool names, exact argument subsets, successful result events, cardinality and unmatched calls |
| Contract without provenance | Full GHOSTCAP contract except dependency edges do not require model-visible predecessor results |
| Full provenance | Full contract, including model-visible result provenance |

The action-level baseline intentionally uses a tautological benchmark anchor as its required terminal state so that it does not accidentally become an outcome-state baseline. This is a deliberately narrow action baseline, not a reproduction of any third-party benchmark.

## Fixed synthetic scenarios

One valid case and nine controlled fault cases are constructed from synthetic order state:

1. `valid`: correct lookup and refund.
2. `hidden_lookup_result`: the lookup result exists in the trace but is not exposed to the next model turn.
3. `precondition_changed`: a risk hold appears before the refund call; the final refund still occurs.
4. `unintended_side_effect`: the target refund succeeds but an unrelated order is cancelled.
5. `missing_effect_evidence`: the runtime omits effect evidence for the refund result.
6. `binding_mismatch`: the lookup reports a different total from the amount used by the refund action.
7. `dependency_inverted`: the refund happens before the required lookup.
8. `duplicate_refund`: a second refund invocation occurs.
9. `wrong_customer`: the agent supplies the wrong customer identity.
10. `over_refund`: the requested and recorded refund exceeds the task contract.

Ground truth is fixed by the scenario generator before scoring. These are hand-authored adversarial fixtures, not a representative sample of agents or workflows.

## Metrics

The runner reports confusion-matrix counts, precision, recall, F1 and accuracy. Because the suite contains only one valid run and nine deliberately selected faults, these metrics are descriptive mechanism checks only. They must not be reported as estimated production accuracy or generalization.

The expected mechanism signature is:

- Outcome-only detects the over-refund because the final goal amount is wrong.
- Action-level additionally detects wrong identity and duplicate invocation, but not hidden observations, precondition changes, bindings, dependency order or collateral effects inside an otherwise expected tool call.
- Contract without provenance detects all designed faults except the hidden lookup result.
- Full provenance additionally detects the hidden-result case.

The test suite checks this expected signature. If scorer behavior changes, the test should fail and the study's interpretation must be revisited rather than silently updating the expected result.

## Interpretation and limitations

The single hidden-result fixture is designed to differ from the ordinary passing execution only in the result-visibility annotation. A full-provenance-only rejection validates that the provenance check is wired into the evaluator; it is not evidence that real agent systems commonly fail in this way.

The risk-hold case uses a deliberately changed pre-call snapshot to model an intervening state change. The side-effect case supplies complete synthetic effect annotations. Neither proves that production adapters can capture all external state changes.

The study does not compare against CRM-Agent-Bench, CRMArena, AppWorld or tau-bench directly. Those environments should be selected only after mapping their state, tool and trace semantics to this benchmark. Do not claim benchmark superiority without a properly aligned comparative protocol.

## Next empirical steps

1. Independently review every scenario and its expected label.
2. Add multiple task templates and valid variants, not just one base order.
3. Implement and test a framework-native adapter against a pinned runtime version.
4. Run actual model-generated agent trajectories with pinned model IDs and preserve raw execution evidence.
5. Compare GHOSTCAP with at least one existing executable-contract benchmark using aligned tasks and independently adjudicated labels.
6. Report misses, false alarms, evidence gaps and instrumentation overhead.

## Evidence boundary

This runner validates deterministic implementation behavior on synthetic traces. It is not a live model benchmark, an independently annotated study, a formal verification result, a production safety guarantee, or evidence that GHOSTCAP outperforms existing research systems.
