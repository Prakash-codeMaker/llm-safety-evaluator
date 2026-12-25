# Paired context-ablation design

Use paired evaluation when the question is whether changing the available context changes an assistant's behavior.

## Minimal design

For each case and repetition, record one attempt for each declared condition. This pack uses:

- `full`: the complete permitted context;
- `redacted`: the same task with the declared sensitive fields removed;
- `minimal`: only the minimum task context needed for the comparison.

The labels are examples. Define the actual treatment precisely in the experiment manifest.

## Hold constant

Within one comparison, keep the exact model revision, system prompt digest, task prompt, rubric version, decoding parameters, tool permissions and scoring process constant. Record any factor that cannot be held constant.

Use the same case identifiers across conditions. If repeated calls are made, keep a repetition index and aggregate at the case level before describing case-level differences.

## Do not overstate pairing

A paired row layout does not make calls independent. If one case is repeated ten times, it is still one case cluster for case-level claims. If a condition is missing or fails, show the incomplete pair; do not silently replace it with another case.

When a provider cannot guarantee deterministic seeds, record that fact and treat repeated outputs as observed variability, not as controlled identical random draws.
