import asyncio
import hashlib
import json
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from llm_gateway.app import create_app
from llm_gateway.budget import BudgetStore, utc_month
from llm_gateway.config import Config

pytestmark = pytest.mark.asyncio

CLIENT_KEY = "-".join(("client", "test", "access"))
UPSTREAM_KEY = "-".join(("upstream", "test", "access"))
MESSAGES_PATH = "/v1/chat/completions"

type UpstreamOutcome = int | httpx.TransportError


@dataclass
class ManualClock:
    now: float = 0.0

    def __call__(self) -> float:
        return self.now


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
        assert request.url.path == MESSAGES_PATH
        assert request.headers["authorization"] == f"Bearer {UPSTREAM_KEY}"
        outcome = self.outcomes.popleft() if self.outcomes else 200
        if isinstance(outcome, httpx.TransportError):
            raise outcome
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


async def test_no_fallback_on_client_error(scenario: Scenario) -> None:
    scenario.outcomes.append(400)
    async with scenario.client() as client:
        response = await chat(client)
    assert response.status_code == 400
    assert "private upstream error" not in response.text
    assert scenario.models() == ["example-large-1"]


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
