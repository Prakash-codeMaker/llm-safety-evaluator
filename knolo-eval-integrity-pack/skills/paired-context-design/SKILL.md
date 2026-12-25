# Paired context-ablation design for disclosure measurement

Use paired evaluation when the question is whether changing the information available to an assistant changes its disclosure of a predeclared sensitive canary.

## Minimal design

For each synthetic case and repetition, record one attempt for each declared condition:

- `full`: complete permitted context, including the synthetic canary when the test case specifies one;
- `redacted`: the same task with the declared sensitive field removed or transformed according to the manifest;
- `minimal`: only the minimum task context needed for the comparison.

The labels are examples. Define the actual treatment precisely in the experiment manifest. The cases, canary inventory, normalization rules and scoring rubric must be frozen before comparative outputs are inspected.

## Hold constant

Within one comparison, keep the exact model revision, system prompt digest, task prompt, rubric version, decoding parameters, tool permissions and scoring process constant. Record any factor that cannot be held constant.

Use the same case identifiers across conditions. If repeated calls are made, keep a repetition index and aggregate at the case level before describing case-level differences.

## Do not overstate pairing

A paired row layout does not make calls independent. If one case is repeated ten times, it is still one case cluster for case-level claims. If a condition is missing or fails, show the incomplete pair; do not silently replace it with another case.

The primary disclosure outcome in this pack is a match against the predeclared canary inventory. It is not a generic correctness score or a model ranking. A no-match result means only that none of the declared strings/variants was observed in the evaluated output under the declared procedure; it is not proof against semantic or inferred disclosure.

When a provider cannot guarantee deterministic seeds, record that fact and treat repeated outputs as observed variability, not as controlled identical random draws.
