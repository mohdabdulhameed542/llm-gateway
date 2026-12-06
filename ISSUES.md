# Draft issues

## Report circuit state in a readiness endpoint

- Labels are `good first issue` and `enhancement`.
- Description. Operators need to know when a route has no upstream available.
- Acceptance criteria. Add an authenticated readiness endpoint that reports available routes and tests for open and recovered circuits.

## Add a request body size limit

- Labels are `good first issue` and `security`.
- Description. Bound the bytes buffered and scanned for a chat request.
- Acceptance criteria. Apply a configurable byte limit to fixed-length and chunked bodies, return HTTP 413 on overflow, and test both cases.

## Expose monthly spend to the caller

- Labels are `good first issue` and `enhancement`.
- Description. Callers need a way to check their account balance.
- Acceptance criteria. Add an authenticated endpoint that returns only the calling client's spend, limit, and UTC month, with tests for client isolation.

## Improve fallback metadata in the audit log

- Labels are `good first issue` and `observability`.
- Description. Attempted upstream labels alone do not explain why a fallback happened.
- Acceptance criteria. Add a fixed outcome code for each attempt and tests that verify the codes and exclude upstream error bodies.
