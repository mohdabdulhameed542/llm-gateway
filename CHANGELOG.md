# Changelog

This file follows the Keep a Changelog format.

## [0.1.0] - 2026-12-06

### Added

- Authenticated chat completions, route listing, and a liveness endpoint.
- Priority routing with upstream fallback and per-upstream circuit breakers.
- SQLite spend tracking, budget-based routing, and refusal once the monthly budget is spent.
- Text guard with a JSON Lines audit log. It detects OpenAI keys, GitHub and Slack tokens, Stripe live keys, and Basic authorization credentials in outbound text.
- Optional chat fields: sampling, stop sequences, choice count, `user`, `safety_identifier`, completion limits, penalties, and seed.
- Upstream base paths, plus configurable limits on request and upstream response size.
- Python checks and a non-root container build in CI.

### Changed

- Non-loopback upstreams must use HTTPS. Upstream error statuses are recorded, and upstream 4xx responses map to 400, 429, or 502.
- Upstream 401, 403, and 404 responses count toward circuit breaker failures.
- SQLite and audit I/O run off the event loop; a failed audit write goes to stderr and the chat response still returns.
- The container binds to all interfaces so a published port reaches it.

### Fixed

- Overlapping redactions are labeled by the longest match.
