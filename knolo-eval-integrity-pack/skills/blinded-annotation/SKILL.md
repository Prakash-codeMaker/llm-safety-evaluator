# Blinded human annotation

Human labels are measurements produced by a rubric and a review process. They are not ground truth merely because a person assigned them.

## Recommended procedure

1. Freeze and version the label rubric before the annotation round.
2. Remove condition names, model names and other cues that reveal the treatment where practical.
3. Randomize presentation order and use stable anonymous item identifiers.
4. Have at least two reviewers independently label a planned subset before resolving disagreements.
5. Preserve the original labels, adjudicated label and adjudication reason separately.
6. Report how many items were double-reviewed and how many were adjudicated.

## Agreement reporting

Report raw agreement and the full label distribution. A chance-adjusted statistic such as Cohen's kappa may be useful for two reviewers on categorical labels, but it can be undefined or misleading when labels are extremely imbalanced or a reviewer uses only one category. Do not report a single agreement statistic without its context.

Utility ratings should be accompanied by the scale anchors and the handling of missing ratings. Do not claim a completed human study until the completed annotation files and protocol exist.
