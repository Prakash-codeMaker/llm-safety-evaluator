# Independent reproduction challenge: run-finalization interleavings

**Exact target commit:** \`697e5e7f2c1e3b58a35cc40a7ae2fb493771fc60\`  
**Pull request:** [#137](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137)  
**Branch:** \`fix/independent-capture-provenance\`  
**Status:** open, draft, unmerged. This is a maintainer-prepared challenge, not an independent finding.

## What we are asking an external reviewer to do

Please try to falsify one or more of the three bounded counterexamples below against the exact commit. Do not merely inspect the model and report agreement. The most useful result is a minimal transaction schedule, executable test or counterexample that disagrees with the implementation or reveals an assumption the model omits.

A reviewer may choose only one challenge. A short negative result is useful when it includes exact commands, environment versions and enough detail for another person to reproduce it.

## Reproduction environment

Requirements:

- Git and Python 3.10 or newer.
- For the concrete database tests: Docker (or a disposable PostgreSQL 16 instance) and permission to create/drop test roles and schema objects in that isolated database.
- No production credentials, customer data, payment-provider access or external service is required.

Fetch the immutable target, not the moving branch head:

\`\`\`bash
git clone https://github.com/Prakash-codeMaker/llm-safety-evaluator.git
cd llm-safety-evaluator
git fetch origin 697e5e7f2c1e3b58a35cc40a7ae2fb493771fc60
git checkout --detach 697e5e7f2c1e3b58a35cc40a7ae2fb493771fc60
git rev-parse HEAD
\`\`\`

The last command must print:

\`\`\`text
697e5e7f2c1e3b58a35cc40a7ae2fb493771fc60
\`\`\`

Run the standard-library-only state model and its unit/mapping tests:

\`\`\`bash
python tools/ghostcap_run_finalization_model.py
python -m unittest discover -s tests -p "test_ghostcap_run_finalization_model.py" -v
\`\`\`

Expected model result on the target commit:

- Reference configuration explores 13 reachable abstract states and finds no invariant violation in this finite model.
- The three deliberately weakened configurations each produce a shortest counterexample.
- Four model tests pass, including a source-level check that every named PostgreSQL regression test exists.

## Concrete PostgreSQL 16 reproduction

Start a disposable PostgreSQL 16 instance locally (one option):

\`\`\`bash
docker run --detach --rm --name ghostcap-pg16 \
  -e POSTGRES_DB=ghostcap_test \
  -e POSTGRES_USER=postgres \
  -e POSTGRES_PASSWORD=postgres \
  -p 5432:5432 postgres:16
\`\`\`

Wait until it accepts connections:

\`\`\`bash
until docker exec ghostcap-pg16 pg_isready -U postgres -d ghostcap_test; do sleep 1; done
\`\`\`

Install the observer extra and point tests at this disposable database:

\`\`\`bash
python -m pip install -e ".[postgres-observer]"
\`\`\`

POSIX shell:

\`\`\`bash
export GHOSTCAP_TEST_POSTGRES_DSN='postgresql://postgres:postgres@127.0.0.1:5432/ghostcap_test'
python -m unittest discover -s tests -p "test_ghostcap_postgres_observer.py" -v
python -m unittest discover -s tests -p "test_ghostcap_postgres_run_end_snapshot.py" -v
\`\`\`

PowerShell:

\`\`\`powershell
$env:GHOSTCAP_TEST_POSTGRES_DSN = "postgresql://postgres:postgres@127.0.0.1:5432/ghostcap_test"
python -m unittest discover -s tests -p "test_ghostcap_postgres_observer.py" -v
python -m unittest discover -s tests -p "test_ghostcap_postgres_run_end_snapshot.py" -v
\`\`\`

The test fixture creates dedicated application and observer roles and resets the named test tables. Use only a disposable database; do not point this variable at a production or shared environment.

## Three concrete counterexamples to challenge

### A. Remove the shared clock-row serialization

**Model mutation:** \`missing_shared_clock_row_lock\`  
**Violated invariant:** \`finalization_used_a_stale_source_snapshot\`

Shortest abstract schedule:

1. Writer opens a transaction.
2. Finalizer reads the clock without taking the shared lock and captures a snapshot.
3. Writer reaches the trigger and acquires the audit-clock row.
4. Writer commits its audit row and source-state change.
5. Finalizer persists its previously captured snapshot and marker.

Concrete PostgreSQL regressions:

- \`PostgresObserverProcessTests.test_audit_clock_serializes_concurrent_writers_in_commit_order\`
- \`PostgresObserverProcessTests.test_finalization_waits_for_uncommitted_write_then_fails_closed\`

Reviewer question: can you find an in-scope transaction schedule in which a write commits without making finalization wait and fail closed, or show that the abstract schedule is not possible under the actual trigger/function definitions?

### B. Remove the expected-watermark comparison

**Model mutation:** \`missing_expected_watermark_check\`  
**Violated invariant:** \`finalization_accepted_an_unobserved_audit_change\`

Shortest abstract schedule:

1. Writer opens a transaction.
2. Writer acquires the shared clock row.
3. Writer commits an audit row and advances the watermark.
4. Finalizer acquires the clock and captures the now-changed state.
5. Without comparing the live watermark to the last observer-accepted watermark, finalizer persists a receipt.

Concrete PostgreSQL regressions:

- \`PostgresObserverProcessTests.test_run_start_watermark_rejects_write_before_first_tool_call\`
- \`PostgresObserverProcessTests.test_finalization_waits_for_uncommitted_write_then_fails_closed\`

Reviewer question: is the expected watermark genuinely tied to all completed observer calls, and can any trigger-covered write advance it without invalidating finalization?

### C. Remove the durable same-run marker check

**Model mutation:** \`missing_same_run_marker_check\`  
**Violated invariant:** \`same_run_write_committed_after_finalization\`

Shortest abstract schedule:

1. Writer opens a transaction but has not reached the trigger.
2. Finalizer takes the shared clock lock, verifies the watermark and captures the snapshot.
3. Finalizer persists its marker and releases the clock.
4. Writer reaches the trigger and acquires the clock.
5. Without checking the marker, writer commits after finalization.

Concrete PostgreSQL regressions:

- \`PostgresObserverProcessTests.test_finalization_fence_rejects_a_delayed_same_run_write\`
- \`PostgresObserverProcessTests.test_finalization_fence_rejects_repeatable_read_writer_with_stale_snapshot\`

Reviewer question: can a transaction opened before finalization still commit an in-scope write bearing the finalized run ID after the marker is durable?

## Machine-readable CI evidence

The PostgreSQL adversarial workflow now uploads a 30-day artifact named `ghostcap-run-finalization-model-<run-id>`. It contains:

- `result.json`: explored reference-model state count, invariant result, each detected mutation, and its shortest counterexample actions and PostgreSQL regression mapping.
- `metadata.json`: the PR head SHA, the actual checkout SHA used by the workflow, and the SHA-256 digest of `result.json`.

This is generated by the same model command used above. The two SHAs are recorded separately because a pull-request workflow may check out GitHub's synthetic merge commit while the challenge intentionally pins the immutable PR-head code revision. Use the recorded values when reporting which source was exercised.

## Existing maintainer CI evidence

On this exact target, the PostgreSQL adversarial workflow [#52814713269](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52814713269) completed successfully:

- Reference model: 13 reachable states explored; no invariant violation in the abstraction.
- All three deliberately weakened protocol variants were detected with counterexamples.
- Model unit/mapping tests: 4/4 passed.
- PostgreSQL observer suite: 19/19 passed.
- Run-end snapshot suite: 20/20 passed.

The broader Tests workflow [#52814713227](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52814713227) passed Python 3.10/3.11/3.12 and PostgreSQL integration. Its dependency-audit job failed on the known, unsuppressed transitive \`pillow 13.0.0 / CVE-2026-137940\` finding. CodeQL [#52814713272](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52814713272), secret scan [#52814713274](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52814713274), and SBOM [#52814713285](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52814713285) passed. The Codex OSS reality-gap job was skipped by its branch selector, not passed.

These results are maintainer-run. They are not independent reproduction, audit, certification or production assurance.

## Explicit assumptions and limits

The model is intentionally bounded to one unobserved writer tagged with the same run ID on \`public.orders.*\`. It abstracts PostgreSQL row-lock behavior; it is not a PostgreSQL semantics model checker. The concrete tests exercise selected schedules with synthetic PostgreSQL 16.

The exercise does not establish:

- protection against superusers, privileged administrators, host/root compromise or post-startup role/grant changes;
- protection if triggers, functions, schema ownership or evidence tables are disabled, replaced or bypassed by privileged actors;
- completeness for another run ID, other tables, external side effects or any scope outside \`public.orders.*\`;
- integrity or anti-rollback guarantees for the observer's local SQLite lifecycle database;
- production deployment safety, customer-system safety, payment-provider behavior or prevention of actions already committed before attestation.

The current observer primarily attests after-action evidence. Its receipt should not be described as a universal execution-prevention control.

## Suggested response format

Please reply with whichever of the following best describes your result:

1. **Reproduced:** exact commit, environment, command, observed output and test/transaction history.
2. **Counterexample found:** minimal schedule or code, invariant violated, impact and a proposed regression.
3. **Model abstraction issue:** which transition or assumption is inaccurate, and how the model should change.
4. **Not reproduced:** exact scope attempted, commands and environment; note any untested areas.
5. **Unable to review:** brief note or referral.

Critical findings and negative results are welcome. No endorsement is requested. Please do not use production data or credentials.
