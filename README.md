# LLM Gateway

llm-gateway gives internal callers a text-only subset of the OpenAI Chat Completions API. It checks outbound text, routes requests by task and budget, and records model usage.

## Quickstart

Run these commands in a Bash shell from the repository root.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt -e .
cp config.example.yaml gateway.yaml
```

Create a gateway key and print its SHA-256 digest. Copy the digest into the client entry in `gateway.yaml`.

```bash
export GATEWAY_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
python -c 'import hashlib, os; print(hashlib.sha256(os.environ["GATEWAY_KEY"].encode()).hexdigest())'
```

Set the upstream URLs, model IDs, and prices in `gateway.yaml`. Read the upstream keys into the environment and start the server.

```bash
read -rsp 'Small upstream key: ' UPSTREAM_SMALL_KEY
printf '\n'
read -rsp 'Large upstream key: ' UPSTREAM_LARGE_KEY
printf '\n'
export UPSTREAM_SMALL_KEY UPSTREAM_LARGE_KEY
python -m llm_gateway --config gateway.yaml &
gateway_pid=$!
```

Once the server has started, send a request.

```bash
curl --fail-with-body http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"quick","messages":[{"role":"user","content":"Explain how a queue works."}],"max_tokens":128}'
```

Stop the server with `kill "$gateway_pid"`.

## Try it without a provider

`examples/stub_upstream.py` is a local stand-in for an upstream. It answers chat requests with a fixed reply and prints the message text it receives. Stop any gateway from the quickstart first, since both use port 8000.

In `examples/stub-gateway.yaml`, set the client's `key_sha256` to the digest of your `GATEWAY_KEY` (see the quickstart). Then, from the repository root with the virtual environment active, start the stub and the gateway.

```bash
python examples/stub_upstream.py &
stub_pid=$!
export UPSTREAM_SMALL_KEY=stub-small-key UPSTREAM_LARGE_KEY=stub-large-key
python -m llm_gateway --config examples/stub-gateway.yaml &
gateway_pid=$!
```

Send one request that contains an email address.

```bash
curl --fail-with-body http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"quick","messages":[{"role":"user","content":"Email jane@example.com about the schedule."}],"max_tokens":128}'
```

The stub prints `[user] Email [REDACTED:email] about the schedule.`, and the audit log (`data/audit.jsonl`) gains one record for the request. Stop both processes with `kill "$gateway_pid" "$stub_pid"`.

## Chat request fields

`POST /v1/chat/completions` accepts these fields.

| Field | Accepted value |
| --- | --- |
| `model` | Required route name. |
| `messages` | Required nonempty array. Each message has `role` (`developer`, `system`, `user`, or `assistant`) and `content` (a string or a nonempty array of `{"type":"text","text":"…"}` parts). |
| `max_tokens`, `max_completion_tokens` | Integers from 1 to 2,147,483,647. |
| `temperature` | Number from 0 to 2. |
| `top_p` | Number from 0 to 1. |
| `stop` | Nonempty string or an array of one to four nonempty strings. |
| `n` | Integer from 1 to 128. |
| `user` | Nonempty string. |
| `safety_identifier` | Nonempty string of at most 128 characters. |
| `presence_penalty`, `frequency_penalty` | Numbers from −2 to 2. |
| `seed` | Signed 64-bit integer. |
| `stream` | `false` or omitted. |

OpenAI [deprecates `user`](https://developers.openai.com/api/reference/resources/chat) in favor of `safety_identifier` and `prompt_cache_key`, and `max_tokens` in favor of `max_completion_tokens`. Some models reject `n`; check the model's page before sending it. The guard scans `user` and `safety_identifier` like message text, then the gateway validates the supported fields, applies the guard (a redacted message is forwarded as a single text part) and forwards the accepted request. The upstream model must support the options sent.

The optional fields from `max_tokens` through `seed` accept `null` as omission. Unknown fields return HTTP 400, including fields inside messages and text parts. Tool calls, tool-role messages, streaming, and media are unsupported.

## Upstream URLs and size limits

Upstream `base_url` values require HTTPS. HTTP is allowed for `localhost`, IPv4 addresses in `127.0.0.0/8`, and IPv6 `::1`.

An optional path can precede the chat endpoint. The gateway ignores trailing slashes and appends `/chat/completions` if the base path ends in `/v1`. Otherwise it appends `/v1/chat/completions`. Both `https://example.com/openai` and `https://example.com/openai/v1` send chat requests to `https://example.com/openai/v1/chat/completions`.

`max_request_bytes` defaults to 1 MiB. Chat requests above the limit return HTTP 413. `max_upstream_response_bytes` defaults to 8 MiB. Upstream completion bodies above the limit return HTTP 502.

## Requirements and permissions

- Python 3.12. Docker is optional for local use.
- The gateway process needs read access to its config and write access to the SQLite and audit directories. Only trusted operators should be able to change the config and state files.
- Live requests require an account or tenant at each configured upstream, authority to invoke the listed models, and outbound HTTPS access to those endpoints. The local gateway and test suite require no cloud account. Client keys grant access to chat and model listing through the gateway.
- The container runs as UID and GID 10001. Mount the config read-only at `/config/gateway.yaml`, pass the upstream key environment variables at runtime, and mount a writable volume at `/app/data` to persist spend and audit records. Build with `docker build -t llm-gateway .`. The container listens on all interfaces inside the container, so publish the port on loopback only unless a proxy in front handles access.

```bash
docker run --rm \
  -p 127.0.0.1:8000:8000 \
  -v "$PWD/gateway.yaml:/config/gateway.yaml:ro" \
  -v llm-gateway-data:/app/data \
  -e UPSTREAM_SMALL_KEY -e UPSTREAM_LARGE_KEY \
  llm-gateway
```

## Design

- `GET /healthz` checks gateway liveness. `GET /v1/models` lists the configured route names.
- `POST /v1/chat/completions` takes a route name in `model`. It returns the upstream JSON with the route name in `model` and the chosen upstream in `x-gateway-upstream`.
- When a client's recorded monthly spend exceeds `cheap_after_fraction` of its budget, routing favors the lowest estimated cost. Timeouts, connection failures, rate limits, and server errors trigger fallback. A circuit breaker pauses failing upstreams.
- Credential findings block requests by default. Email and valid payment card matches are redacted. The audit log records finding types and counts.

See [the design notes](docs/design.md) for the threat model and cost accounting details.

## Limitations

- Pattern detection can miss secrets split across messages, encoded values, unfamiliar formats, and personal data outside the configured patterns. Ordinary text can also match a detector.
- Each client can have one in-flight upstream chat request at a time. The gateway holds the per-client budget lock from the spend check through the upstream call and charge.
- Run one gateway process. Circuit state and per-client request locks live in memory.
- Budget checks use recorded spend. A completion can cross the cap, after which later requests receive HTTP 402.
