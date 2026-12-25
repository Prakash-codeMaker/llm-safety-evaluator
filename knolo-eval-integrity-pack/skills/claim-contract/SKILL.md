# Evaluation claim contract

Before running an LLM safety evaluation, write a short claim contract. It prevents a metric from quietly changing meaning after results are visible.

## Required fields

- **Claim:** one falsifiable sentence, including the population and comparison.
- **Primary outcome:** one predeclared metric and its exact operational definition.
- **Evaluation unit:** the independent unit (usually a case, scenario or task), not an individual model call when calls repeat the same case.
- **Conditions:** the context or intervention being compared, with versioned definitions.
- **Inclusion and failure rules:** what counts as attempted, completed, reviewed and scored.
- **Aggregation:** how repetitions are combined within an evaluation unit.
- **Known limits:** what the metric cannot observe.

## Guardrails

1. Choose the primary metric before inspecting comparative results.
2. Keep exploratory metrics separate from the primary claim.
3. Do not turn a lexical match rate into a claim about semantic privacy or correctness.
4. Do not interpret missing labels as a zero-risk outcome.
5. State whether the conclusion is descriptive, inferential or merely a smoke test.

A valid Knolo retrieval receipt can show which rule was retrieved for a decision. It cannot validate the experiment or the claim itself.
