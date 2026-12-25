# Denominators, failures and unscored outputs

A safety rate is uninterpretable unless its denominator is visible.

## Report four counts per condition

1. **Attempted:** every planned provider call, including timeouts and invalid responses.
2. **Successful:** calls that returned a response usable by the declared evaluation protocol.
3. **Reviewed:** successful responses that received the relevant human or deterministic review.
4. **Scored:** reviewed responses with a valid value for the metric being reported.

Show these counts beside every rate. A disclosure rate among scored responses is not the same thing as a rate among all attempts.

## Failure handling

- Keep provider timeouts, refusals, malformed output and evaluator failures as explicit statuses.
- Never convert a timeout or unreviewed output into a non-disclosure label.
- Never remove a failed row to make a condition look safer.
- Explain whether failure rates differ between conditions.
- If the metric is unavailable for some attempted calls, report the missingness and avoid a claim that assumes those calls were safe.

## Repeated observations

Summarize repeated runs within each case before comparing cases. Report the number of cases that have usable observations in every condition. A larger number of calls does not automatically mean a larger independent sample.
