# Changelog

This file follows the Keep a Changelog format.

## [Unreleased]

### Added

- Accept eight more chat options covering sampling, stop sequences, choice count, user labels, completion limits, penalties, and seeds.
- Support upstream base paths and configurable chat request and upstream response size limits.
- Detect OpenAI keys, GitHub and Slack tokens, Stripe live keys, and Basic authorization credentials in outbound text.

### Changed

- Require HTTPS for non-loopback upstreams. Record upstream error statuses and map upstream 4xx responses to 400, 429, or 502.
- Count upstream 401, 403, and 404 as circuit breaker failures.
- Run SQLite and audit I/O off the event loop. Log failed audit writes to stderr while returning the chat response.

### Fixed

- Label overlapping redactions using the longest match.

## [0.1.0] - 2026-12-06

### Added

- Authenticated chat completions and route listing, with a liveness endpoint.
- Priority routing, upstream fallback, and per-upstream circuit breakers.
- SQLite spend tracking, budget-based routing, and monthly refusal.
- Configurable text guard and JSON Lines audit log.
- Python checks and a non-root container build in CI.
