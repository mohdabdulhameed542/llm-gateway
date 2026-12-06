# LLM Gateway

llm-gateway gives internal callers one OpenAI-compatible endpoint for chat completions. It checks outbound message text, routes requests by task and budget, and records an audit trail for model usage.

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

## Requirements and permissions

- Python 3.12. Docker is optional for local use.
- The gateway process needs read access to its config and write access to the SQLite and audit directories. Only trusted operators should be able to change the config and state files.
- Live requests require an account or tenant at each configured upstream, authority to invoke the listed models, and outbound HTTPS access to those endpoints. The local gateway and test suite require no cloud account. Client keys grant access to chat and model listing through the gateway.
- The container runs as UID and GID 10001. Mount the config read-only at `/config/gateway.yaml`, pass the upstream key environment variables at runtime, and mount a writable volume at `/app/data` to persist spend and audit records. Build with `docker build -t llm-gateway .`.

## Design

- `GET /healthz` checks gateway liveness. `GET /v1/models` lists the configured route names.
- `POST /v1/chat/completions` takes a route name in `model`. It returns the upstream JSON with the route name in `model` and the chosen upstream in `x-gateway-upstream`.
- Requests above the configured budget fraction favor the lowest estimated cost. Timeouts, connection failures, rate limits, and server errors trigger fallback. A circuit breaker pauses failing upstreams.
- Credential findings block requests by default. Email and valid payment card matches are redacted. The audit log records finding types and counts.

See [the design notes](docs/design.md) for the threat model and cost accounting details.

## Limitations

- Chat accepts text strings or arrays of text parts. Streaming, media, and tool calls are outside the supported request shape.
- Pattern detection can miss secrets split across messages, encoded values, unfamiliar formats, and personal data outside the configured patterns. Ordinary text can also match a detector.
- Run one gateway process. Circuit state and per-client request locks live in memory.
- Budget checks use recorded spend. A completion can cross the cap, after which later requests receive HTTP 402.
