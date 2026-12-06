import asyncio
import hashlib
import json
from collections import deque
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from threading import get_ident

import httpx
import pytest
from pydantic import AnyHttpUrl

from llm_gateway.app import create_app
from llm_gateway.audit import AuditEvent, AuditLog
from llm_gateway.budget import BudgetStore, utc_month
from llm_gateway.config import Config

pytestmark = pytest.mark.asyncio

CLIENT_KEY = "-".join(("client", "test", "access"))
UPSTREAM_KEY = "-".join(("upstream", "test", "access"))
MESSAGES_PATH = "/v1/chat/completions"

type UpstreamOutcome = int | httpx.TransportError | httpx.Response


@dataclass
class ManualClock:
    now: float = 0.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Chunks(httpx.AsyncByteStream):
    chunks: tuple[bytes, ...]
    reads: int = 0
    closed: bool = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.reads += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class Scenario:
    config: Config
    clock: ManualClock = field(default_factory=ManualClock)
    requests: list[httpx.Request] = field(default_factory=list)
    outcomes: deque[UpstreamOutcome] = field(default_factory=deque)
    response_json: dict[str, object] = field(
        default_factory=lambda: {
            "id": "completion",
            "model": "upstream-model",
            "choices": [{"message": {"role": "assistant", "content": "test answer"}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 7},
        }
    )

    def upstream(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.headers["authorization"] == f"Bearer {UPSTREAM_KEY}"
        outcome = self.outcomes.popleft() if self.outcomes else 200
        if isinstance(outcome, httpx.TransportError):
            raise outcome
        if isinstance(outcome, httpx.Response):
            return outcome
        body = (
            self.response_json
            if outcome == 200
            else {"detail": "private upstream error"}
        )
        return httpx.Response(outcome, json=body)

    @asynccontextmanager
    async def client(self) -> AsyncIterator[httpx.AsyncClient]:
        app = create_app(
            self.config,
            transport=httpx.MockTransport(self.upstream),
            breaker_clock=self.clock,
        )
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://gateway.example.com",
            ) as client,
        ):
            yield client

    def models(self) -> list[str]:
        return [json.loads(request.content)["model"] for request in self.requests]

    def audits(self) -> list[dict[str, object]]:
        return [
            json.loads(line) for line in self.config.audit_log.read_text().splitlines()
        ]


@pytest.fixture
def scenario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    monkeypatch.setenv("PRIMARY_TEST_KEY", UPSTREAM_KEY)
    monkeypatch.setenv("BACKUP_TEST_KEY", UPSTREAM_KEY)
    config = Config.model_validate(
        {
            "clients": [
                {
                    "name": "test-client",
                    "key_sha256": hashlib.sha256(CLIENT_KEY.encode()).hexdigest(),
                    "monthly_budget_usd": "1",
                }
            ],
            "upstreams": {
                "primary": {
                    "base_url": "https://primary.example.com",
                    "key_env": "PRIMARY_TEST_KEY",
                    "model": "example-large-1",
                    "input_usd_per_million": "2",
                    "output_usd_per_million": "3",
                    "timeout": 5,
                },
                "backup": {
                    "base_url": "https://backup.example.com",
                    "key_env": "BACKUP_TEST_KEY",
                    "model": "example-small-1",
                    "input_usd_per_million": "1",
                    "output_usd_per_million": "1",
                    "timeout": 3,
                },
            },
            "routes": {"code": ["primary", "backup"], "quick": ["backup"]},
            "breaker": {"failures": 2, "cooldown_seconds": 10},
            "cheap_after_fraction": "0.75",
            "audit_log": tmp_path / "audit.jsonl",
            "budget_db": tmp_path / "budget.sqlite3",
        }
    )
    return Scenario(config)


async def chat(
    client: httpx.AsyncClient,
    *,
    key: str | None = CLIENT_KEY,
    model: str = "code",
    content: str | list[dict[str, str]] = "test prompt",
    stream: bool | None = None,
    fields: Mapping[str, object] | None = None,
) -> httpx.Response:
    headers = {"Authorization": f"Bearer {key}"} if key is not None else None
    payload: dict[str, object] = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 12,
        "temperature": 0.5,
    }
    if stream is not None:
        payload["stream"] = stream
    if fields is not None:
        payload.update(fields)
    return await client.post(MESSAGES_PATH, json=payload, headers=headers)


@pytest.mark.parametrize("key", [None, "wrong-value"])
async def test_rejects_invalid_auth(scenario: Scenario, key: str | None) -> None:
    async with scenario.client() as client:
        response = await chat(client, key=key)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert not scenario.requests
    assert scenario.audits()[0]["client"] is None


async def test_health_and_model_list(scenario: Scenario) -> None:
    async with scenario.client() as client:
        health = await client.get("/healthz")
        unauthorized = await client.get("/v1/models")
        models = await client.get(
            "/v1/models", headers={"Authorization": f"Bearer {CLIENT_KEY}"}
        )
    assert health.json() == {"status": "ok"}
    assert unauthorized.status_code == 401
    assert models.status_code == 200
    assert models.json()["object"] == "list"
    assert [entry["id"] for entry in models.json()["data"]] == ["code", "quick"]
    assert not scenario.requests


async def test_unknown_route_and_streaming(scenario: Scenario) -> None:
    async with scenario.client() as client:
        unknown = await chat(client, model="unconfigured-route")
        streaming = await chat(client, stream=True)
    assert unknown.status_code == 404
    assert streaming.status_code == 400
    assert not scenario.requests
    assert scenario.audits()[0]["route"] is None


async def test_route_order_and_model_rewrite(scenario: Scenario) -> None:
    async with scenario.client() as client:
        response = await chat(client, stream=False)
    assert scenario.models() == ["example-large-1"]
    assert scenario.requests[0].url.path == MESSAGES_PATH
    assert response.status_code == 200
    assert response.headers["x-gateway-upstream"] == "primary"
    assert response.json() == {**scenario.response_json, "model": "code"}
    payload = json.loads(scenario.requests[0].content)
    assert payload["max_tokens"] == 12
    assert payload["temperature"] == 0.5
    assert payload["stream"] is False
    entry = scenario.audits()[0]
    assert entry["request_id"] == response.headers["x-request-id"]
    assert entry["upstreams_tried"] == ["primary"]
    assert entry["upstream_chosen"] == "primary"
    assert entry["prompt_tokens"] == 3
    assert entry["completion_tokens"] == 7
    assert entry["cost_usd"] == 0.000027


@pytest.mark.parametrize("stop", ["END", ["END", "DONE", "QUIT", "FINISH"]])
async def test_optional_chat_fields_are_forwarded(
    scenario: Scenario, stop: str | list[str]
) -> None:
    fields = {
        "top_p": 1,
        "stop": stop,
        "n": 128,
        "user": "client-42",
        "safety_identifier": "hashed-client-42",
        "max_completion_tokens": 42,
        "presence_penalty": -2,
        "frequency_penalty": 2,
        "seed": -(2**63),
    }
    async with scenario.client() as client:
        response = await chat(client, fields=fields)
    assert response.status_code == 200
    forwarded = json.loads(scenario.requests[0].content)
    assert {name: forwarded[name] for name in fields} == fields


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("top_p", "0.5"),
        ("top_p", -0.1),
        ("top_p", 1.1),
        ("stop", ["one", 2]),
        ("stop", ["one"] * 5),
        ("stop", []),
        ("n", True),
        ("n", 0),
        ("n", 129),
        ("user", 42),
        ("user", ""),
        ("safety_identifier", ""),
        ("safety_identifier", "x" * 129),
        ("max_completion_tokens", 1.5),
        ("max_completion_tokens", 0),
        ("max_completion_tokens", 2**31),
        ("presence_penalty", True),
        ("presence_penalty", -2.1),
        ("frequency_penalty", "0"),
        ("frequency_penalty", 2.1),
        ("seed", 1.5),
        ("seed", 2**63),
        ("seed", -(2**63) - 1),
        ("unknown_field", "value"),
        ("tools", []),
        ("messages", [{"role": "tool", "content": "result"}]),
        ("messages", [{"role": "assistant", "content": "text", "tool_calls": []}]),
        ("messages", [{"role": "user", "content": [{"type": "image_url"}]}]),
    ],
)
async def test_invalid_chat_fields_return_400(
    scenario: Scenario, field: str, value: object
) -> None:
    async with scenario.client() as client:
        response = await chat(client, fields={field: value})
    assert response.status_code == 400
    assert not scenario.requests


@pytest.mark.parametrize("field", ["user", "safety_identifier", "stop"])
async def test_guard_checks_optional_text_fields(
    scenario: Scenario, field: str
) -> None:
    key = "".join(("sk", "-proj", "-", "Ab3_9" * 5))
    async with scenario.client() as client:
        response = await chat(client, fields={field: key})
    assert response.status_code == 422
    assert not scenario.requests
    assert scenario.audits()[0]["guard_findings"] == {"openai_key": 1}


@pytest.mark.parametrize(
    "failure", [500, 429, httpx.ReadTimeout("test"), httpx.ConnectError("test")]
)
async def test_fallback(scenario: Scenario, failure: UpstreamOutcome) -> None:
    scenario.outcomes.append(failure)
    async with scenario.client() as client:
        response = await chat(client)
    assert response.status_code == 200
    assert response.headers["x-gateway-upstream"] == "backup"
    assert scenario.models() == ["example-large-1", "example-small-1"]
    assert scenario.audits()[0]["upstreams_tried"] == ["primary", "backup"]


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, 400),
        (401, 502),
        (402, 502),
        (403, 502),
        (404, 502),
        (418, 502),
        (422, 400),
    ],
)
async def test_upstream_client_error_mapping(
    scenario: Scenario, status: int, expected: int
) -> None:
    scenario.outcomes.append(status)
    async with scenario.client() as client:
        response = await chat(client)
    assert response.status_code == expected
    assert response.json() == {"error": {"message": "Upstream rejected the request."}}
    assert "www-authenticate" not in response.headers
    assert scenario.models() == ["example-large-1"]
    assert scenario.audits()[0]["upstream_error_statuses"] == {"primary": status}


async def test_rate_limit_is_returned_when_all_attempts_are_rate_limited(
    scenario: Scenario,
) -> None:
    scenario.outcomes.extend([429, 429])
    async with scenario.client() as client:
        response = await chat(client)
    assert response.status_code == 429
    assert response.json() == {"error": {"message": "Upstream is unavailable."}}
    assert scenario.audits()[0]["upstream_error_statuses"] == {
        "primary": 429,
        "backup": 429,
    }


@pytest.mark.parametrize("status", [401, 403, 404])
async def test_upstream_misconfiguration_opens_breaker(
    scenario: Scenario, status: int
) -> None:
    scenario.outcomes.extend([status, status])
    async with scenario.client() as client:
        assert (await chat(client)).status_code == 502
        assert (await chat(client)).status_code == 502
        response = await chat(client)
    assert response.headers["x-gateway-upstream"] == "backup"
    assert scenario.models() == [
        "example-large-1",
        "example-large-1",
        "example-small-1",
    ]


async def test_breaker_skips_and_recovers(scenario: Scenario) -> None:
    scenario.outcomes.extend([500, 200, 500, 200])
    async with scenario.client() as client:
        for _ in range(3):
            response = await chat(client)
            assert response.headers["x-gateway-upstream"] == "backup"
        assert scenario.models() == [
            "example-large-1",
            "example-small-1",
            "example-large-1",
            "example-small-1",
            "example-small-1",
        ]
        scenario.clock.now += 10
        recovered = await chat(client)
        after = await chat(client)
    assert recovered.headers["x-gateway-upstream"] == "primary"
    assert after.headers["x-gateway-upstream"] == "primary"


async def test_budget_exhaustion_persists(scenario: Scenario) -> None:
    scenario.config.clients[0].monthly_budget_usd = Decimal("0.000027")
    async with scenario.client() as client:
        assert (await chat(client)).status_code == 200
    async with scenario.client() as client:
        assert (await chat(client)).status_code == 402
    assert scenario.models() == ["example-large-1"]
    assert BudgetStore(scenario.config.budget_db).spent(
        "test-client", utc_month()
    ) == Decimal("0.000027")


async def test_audit_write_failure_preserves_response_and_charge(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    loop_thread = get_ident()

    def fail(log: AuditLog, event: AuditEvent) -> None:
        assert get_ident() != loop_thread
        raise OSError("private audit path")

    monkeypatch.setattr(AuditLog, "append", fail)
    async with scenario.client() as client:
        response = await chat(client)
    assert response.status_code == 200
    assert response.json() == {**scenario.response_json, "model": "code"}
    stderr = capsys.readouterr().err
    assert (
        f"Audit write failed for request {response.headers['x-request-id']} (OSError)"
        in stderr
    )
    assert "private audit path" not in stderr
    assert BudgetStore(scenario.config.budget_db).spent(
        "test-client", utc_month()
    ) == Decimal("0.000027")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/v1", "/v1/chat/completions"),
        ("/openai/v1/", "/openai/v1/chat/completions"),
        ("/openai", "/openai/v1/chat/completions"),
        ("/openai/v10", "/openai/v10/v1/chat/completions"),
    ],
)
async def test_upstream_base_paths(
    scenario: Scenario, path: str, expected: str
) -> None:
    scenario.config.upstreams["primary"].base_url = AnyHttpUrl(
        f"https://primary.example.com{path}"
    )
    async with scenario.client() as client:
        response = await chat(client)
    assert response.status_code == 200
    assert scenario.requests[0].url.path == expected


@pytest.mark.parametrize("declared", ["100", "1", None])
async def test_request_size_limit(scenario: Scenario, declared: str | None) -> None:
    scenario.config.max_request_bytes = 16
    body = Chunks((b" " * 8, b" " * 9, b"unread"))
    headers = {"Authorization": f"Bearer {CLIENT_KEY}"}
    if declared is not None:
        headers["Content-Length"] = declared
    async with scenario.client() as client:
        response = await client.post(MESSAGES_PATH, content=body, headers=headers)
    assert response.status_code == 413
    assert body.reads == (0 if declared == "100" else 2)
    assert not scenario.requests
    assert scenario.audits()[0]["status"] == 413


async def test_request_and_response_at_size_limits(scenario: Scenario) -> None:
    request = b'{"model":"code","messages":[{"role":"user","content":"text"}]}'
    response_body = b'{"choices":[]}'
    scenario.config.max_request_bytes = len(request)
    scenario.config.max_upstream_response_bytes = len(response_body)
    scenario.outcomes.append(httpx.Response(200, stream=Chunks((response_body,))))
    async with scenario.client() as client:
        response = await client.post(
            MESSAGES_PATH,
            content=request,
            headers={"Authorization": f"Bearer {CLIENT_KEY}"},
        )
    assert response.status_code == 200
    assert response.json() == {"choices": [], "model": "code"}


async def test_upstream_response_size_limit(scenario: Scenario) -> None:
    scenario.config.max_upstream_response_bytes = 16
    body = Chunks((b" " * 8, b" " * 9, b"unread"))
    scenario.outcomes.append(httpx.Response(200, stream=body))
    async with scenario.client() as client:
        response = await chat(client)
    assert response.status_code == 502
    assert response.json() == {"error": {"message": "Upstream response is too large."}}
    assert body.reads == 2
    assert body.closed
    assert scenario.models() == ["example-large-1"]
    assert BudgetStore(scenario.config.budget_db).spent("test-client", utc_month()) == 0


async def test_concurrent_requests_check_updated_budget(scenario: Scenario) -> None:
    scenario.config.clients[0].monthly_budget_usd = Decimal("0.000027")
    async with scenario.client() as client:
        responses = await asyncio.gather(chat(client), chat(client))
    assert sorted(response.status_code for response in responses) == [200, 402]
    assert len(scenario.requests) == 1


async def test_budget_prefers_cheaper(scenario: Scenario) -> None:
    store = BudgetStore(scenario.config.budget_db)
    store.charge("test-client", utc_month(), Decimal("0.80"))
    async with scenario.client() as client:
        response = await chat(client)
    assert response.headers["x-gateway-upstream"] == "backup"
    assert scenario.models() == ["example-small-1"]


async def test_budget_estimates_missing_usage_fields(scenario: Scenario) -> None:
    scenario.response_json["usage"] = {"prompt_tokens": 0}
    async with scenario.client() as client:
        assert (await chat(client, content="abcdefghx")).status_code == 200
        del scenario.response_json["usage"]
        assert (await chat(client, content="abcdefghx")).status_code == 200
    first, second = scenario.audits()
    assert first["prompt_tokens"] == 0
    assert second["prompt_tokens"] == 3
    assert first["completion_tokens"] == second["completion_tokens"] == 3


async def test_guard_and_audit_do_not_disclose_values(scenario: Scenario) -> None:
    credential = "".join(("AK", "IA", "0A1B2C3D", "4E5F6G7H"))
    email = "@".join(("demo", "example.com"))
    marker = "private prompt marker"
    async with scenario.client() as client:
        rejected = await chat(client, content=f"{marker} {credential}")
        accepted = await chat(
            client,
            content=[
                {"type": "text", "text": f"{marker} demo"},
                {"type": "text", "text": f"@{email.split('@')[1]}"},
            ],
        )
    assert rejected.status_code == 422
    assert rejected.json()["error"]["finding_types"] == ["cloud_access_key"]
    assert credential not in rejected.text
    assert accepted.status_code == 200
    assert len(scenario.requests) == 1
    forwarded = json.loads(scenario.requests[0].content)
    assert forwarded["messages"][0]["content"] == [
        {"type": "text", "text": f"{marker} [REDACTED:email]"}
    ]
    audit = scenario.config.audit_log.read_text()
    for value in (CLIENT_KEY, UPSTREAM_KEY, credential, email, marker, "test answer"):
        assert value not in audit
    blocked, redacted = scenario.audits()
    assert blocked["guard_findings"] == {"cloud_access_key": 1}
    assert blocked["upstreams_tried"] == []
    assert redacted["guard_findings"] == {"email": 1}


async def test_blocks_uninspected_input_shapes(scenario: Scenario) -> None:
    async with scenario.client() as client:
        response = await client.post(
            MESSAGES_PATH,
            json={
                "model": "code",
                "messages": [{"role": "user", "content": {"text": "value"}}],
            },
            headers={"Authorization": f"Bearer {CLIENT_KEY}"},
        )
    assert response.status_code == 400
    assert not scenario.requests
