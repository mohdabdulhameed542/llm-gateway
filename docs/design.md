# Design

## Trust boundary

The gateway provides one place to enforce request checks and record model usage. To make it an egress control, keep provider keys in the gateway process and restrict caller workloads to reaching providers through the gateway. Access to the host, the config, or a separate route to an upstream can bypass the control. Treat upstreams as recipients of the text that passes the guard and use HTTPS for live deployments.

## Egress guard

The guard checks message text, `user`, `safety_identifier`, and each `stop` sequence before attempting an upstream. It detects private key PEM headers, cloud access keys, JWTs, bearer and Basic authorization values, OpenAI keys, GitHub and Slack tokens, Stripe live keys, password-bearing connection strings, high-entropy assignment values, email addresses, and plausible payment card numbers using the Luhn checksum. Text parts are scanned together within each message. A redacted text-part message is sent as one text part.

Each finding type can block or redact. If any type blocks, the gateway returns HTTP 422 with the blocked finding types. Redaction replaces overlapping matches with a single placeholder labeled with the longest match's finding type.

Pattern and entropy checks are heuristic. They can miss obfuscated or fragmented values, unsupported identifiers, names, addresses, and information whose sensitivity depends on context. They can also match benign text. The guard checks requests only. Treat returned model content as untrusted.

## Keys and request metadata

Use random, high-entropy gateway keys. The config stores SHA-256 digests, and the gateway compares the supplied digest with every configured digest using constant-time comparison. Upstream keys come from environment variables and are sent in the authorization header for that upstream. Requests carry only the accepted chat fields. Caller headers and upstream cookies stay out of subsequent outbound requests.

The gateway appends one JSON Lines record per chat or model-list request. It records the request ID, known client and route labels, attempted and selected upstreams, upstream error statuses, gateway status, latency, tokens, cost, and finding counts. It keeps unknown route values, prompts, completions, and keys out of the audit log. A failed append emits a request ID to stderr and leaves the response and any recorded charge intact. Keep config labels free of secrets and personal data. Protect the log and SQLite files with filesystem permissions.

## Failure and spend

The gateway tries a route in configured order unless recorded spend favors cheaper upstreams. It advances on transport errors, timeouts, HTTP 429, and upstream 5xx. A final upstream HTTP 429 returns 429. Upstream HTTP 400 and 422 stop the request with a generic HTTP 400. Other upstream 4xx responses stop the request with a generic HTTP 502. Upstream HTTP 401, 403, and 404 count as circuit breaker failures. After the failure threshold and cooldown, a circuit admits one probe. A successful probe restores normal routing.

Spend is recorded per client for the UTC calendar month in which the request was admitted. Requests for the same client are serialized through accounting in the single process. The gateway charges a successful completion using upstream token counts where available. For missing counts it estimates one token per four characters of forwarded prompt or returned completion text, rounded up. An upstream can bill for work the gateway times out on, so the gateway ledger can differ from the upstream invoice.

Above the spend fraction, the gateway sorts candidates by estimated cost. The output estimate uses `max_completion_tokens`, then `max_tokens`, then 256, and multiplies that value by `n` (1 by default). Equal estimates keep configured order. At the budget cap the gateway refuses further chat requests until the next month. Actual completion cost can put spend over the cap.
