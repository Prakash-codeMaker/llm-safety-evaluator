# GHOSTCAP capture lifecycle: adversarial review notes

## Scope

This note records the capture-ledger properties exercised by
`tests/test_ghostcap_capture_concurrency.py`. It is deliberately limited to
the service's durable event lifecycle; it does not claim end-to-end producer
completeness.

## New deterministic regressions

1. **Concurrent append serialization.** Twelve worker threads append distinct
   tool-call events to one run, then twelve workers append the corresponding
   results. The test checks that every accepted event receives one unique,
   contiguous service-assigned sequence number and that the completed run can
   be sealed.
2. **Rejected-write rollback.** An unmatched result is rejected before a
   corresponding call exists. A subsequent valid call/result pair must still
   receive the next contiguous sequence numbers and the run must remain
   sealable. This checks that a rejected transaction does not leave a partial
   event/index write or consume a sequence number.

## Existing coverage retained

The capture-service suite already tests duplicate call/result rejection,
unmatched results, incomplete runs, invalid visibility references, state
snapshot ordering, append-only database triggers, instrumentation diagnostics,
cancelled sink acknowledgements, and one-time sealing/consumption. These new
tests complement rather than replace those cases.

## Important producer-side omission boundary

The capture service assigns sequence numbers to events it receives. That
prevents a caller from choosing or reordering the stored sequence numbers,
but it cannot infer that an event was never sent. If a producer omits an event
and also omits the corresponding instrumentation diagnostic, the resulting
signed stream can be internally consistent while incomplete. A service
signature authenticates the stream received; it is not proof that the producer
emitted every lifecycle event or that an external action occurred.

Accordingly, a missing producer event must not be described as detected by
these tests. Stronger completeness requires an independent observation or
trusted runtime boundary that can attest expected lifecycle transitions and
detect missing producer messages. A producer-generated count or final digest
alone is not independent if the same producer can omit both the event and its
summary. This PR documents the boundary and adds deterministic service-level
tests; it does not claim to solve producer-side omission.

## Validation

Run:

```bash
python -m unittest discover -s tests -p "test_ghostcap_capture_concurrency.py" -v
python -m unittest discover -s tests -p "test_ghostcap_capture_service.py" -v
```

The GitHub Actions result on the PR head is the authoritative hosted
validation record. No test result is claimed until those jobs complete.
