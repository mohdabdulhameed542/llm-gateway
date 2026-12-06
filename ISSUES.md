# Good first issues

## Report circuit state in a readiness endpoint

Operators cannot tell when a route has no upstream able to take a request. Add an authenticated readiness endpoint that marks a route ready while at least one of its upstreams can take a request (closed circuit, or half-open with its single probe not yet in flight). It reports the route not ready when every candidate upstream's circuit is open or its single half-open probe is in flight.

Labels: `good first issue`, `enhancement`

Done when tests cover four cases: every circuit open (not ready), one open and one closed (ready), the all-open route after a successful probe (ready), and every candidate upstream either open or with its single half-open probe in flight (not ready).

While the single half-open probe is in flight, a second request to that upstream is not admitted; a test covers this state.

## Expose monthly spend to the caller

Add an authenticated endpoint that returns the calling client's recorded spend, monthly limit, and UTC month. It must never return another client's numbers.

Labels: `good first issue`, `enhancement`

- Tests: two clients with different spend each see only their own figures.

## Add a dry-run mode to the guard

Labels: `good first issue`, `security`

Teams adding a new pattern want to see what it would catch before it blocks traffic. Add a per-pattern `mode: audit` option that records the finding in the audit log but lets the request through unchanged.

**Acceptance criteria**

1. An `audit` pattern never changes the text or the response status.
2. The audit log counts its findings under the pattern name.
3. A config test rejects an unknown mode.

## Record the fallback reason per attempt

Labels: `good first issue`, `observability`

The audit log lists the upstreams attempted but not why each one was skipped. Store a fixed outcome code (for example `timeout`, `rate_limited`, `server_error`, `circuit_open`) for every attempt. Tests should check the codes and confirm that upstream error bodies never reach the log.
