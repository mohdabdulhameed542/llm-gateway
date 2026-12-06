import asyncio
import hashlib
import hmac
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from time import monotonic
from typing import Annotated, Literal, cast

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .audit import AuditEvent, AuditLog
from .budget import BudgetStore, Usage, estimate_tokens, measure_usage, utc_month
from .config import ClientConfig, Config, load_keys
from .guard import Finding, scan
from .router import Router
from .upstream import UpstreamError


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class TextPart(RequestModel):
    type: Literal["text"]
    text: str


class Message(RequestModel):
    role: Literal["developer", "system", "user", "assistant"]
    content: str | Annotated[list[TextPart], Field(min_length=1)]

    def text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        return "".join(part.text for part in self.content)

    def replace_text(self, text: str) -> None:
        if isinstance(self.content, str):
            self.content = text
        else:
            self.content = [TextPart(type="text", text=text)]


class ChatRequest(RequestModel):
    model: str = Field(min_length=1)
    messages: list[Message] = Field(min_length=1)
    max_tokens: int | None = Field(default=None, gt=0, le=2**31 - 1)
    temperature: float | None = Field(default=None, ge=0, le=2, allow_inf_nan=False)
    stream: bool = False


def _error(
    status: int, message: str, *, findings: set[Finding] | None = None
) -> JSONResponse:
    body: dict[str, object] = {"message": message}
    if findings:
        body["finding_types"] = sorted(findings)
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse({"error": body}, status_code=status, headers=headers)


class Gateway:
    def __init__(self, config: Config, router: Router) -> None:
        self.config = config
        self.router = router
        self.budget = BudgetStore(config.budget_db)
        self.audit = AuditLog(config.audit_log)
        self.clients = [
            (bytes.fromhex(client.key_sha256), client) for client in config.clients
        ]
        self.client_locks = {client.name: asyncio.Lock() for client in config.clients}

    def authenticate(self, request: Request) -> ClientConfig | None:
        headers = request.headers.getlist("Authorization")
        if len(headers) != 1:
            return None
        parts = headers[0].split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None
        digest = hashlib.sha256(parts[1].encode("utf-8")).digest()
        authenticated = None
        for key_hash, client in self.clients:
            if hmac.compare_digest(digest, key_hash):
                authenticated = client
        return authenticated

    async def chat(
        self, request: Request, client: ClientConfig, event: AuditEvent
    ) -> Response:
        try:
            chat = ChatRequest.model_validate_json(await request.body())
        except ValidationError:
            return _error(400, "Invalid chat request.")
        if chat.model in self.config.routes:
            event.route = chat.model
        if chat.stream:
            return _error(400, "Streaming is unavailable.")
        if event.route is None:
            return _error(404, "Unknown route.")

        blocked: set[Finding] = set()
        prompt_chars = 0
        for message in chat.messages:
            original = message.text()
            result = scan(original, self.config.guard)
            blocked.update(result.blocked)
            event.guard_findings.update(result.findings)
            if result.text != original:
                message.replace_text(result.text)
            prompt_chars += len(result.text)
        if blocked:
            return _error(422, "Request blocked by the egress guard.", findings=blocked)

        estimate = Usage(estimate_tokens(prompt_chars), chat.max_tokens or 256)
        async with self.client_locks[client.name]:
            month = utc_month()
            spent = self.budget.spent(client.name, month)
            if spent >= client.monthly_budget_usd:
                return _error(402, "Monthly budget exhausted.")
            prefer_cheaper = (
                spent > client.monthly_budget_usd * self.config.cheap_after_fraction
            )
            try:
                data = await self.router.complete(
                    event.route,
                    chat.model_dump(mode="json", exclude_none=True),
                    estimate,
                    prefer_cheaper,
                    event,
                )
            except UpstreamError as error:
                return _error(error.status, str(error))
            chosen = event.upstream_chosen
            assert chosen is not None
            usage = measure_usage(data, estimate.prompt_tokens)
            cost = usage.cost(self.config.upstreams[chosen])
            event.usage = usage
            event.cost_usd = float(cost)
            self.budget.charge(client.name, month, cost)

        data["model"] = event.route
        return Response(
            json.dumps(data, allow_nan=False, separators=(",", ":")),
            media_type="application/json",
            headers={"x-gateway-upstream": chosen},
        )

    async def models(
        self, request: Request, client: ClientConfig, event: AuditEvent
    ) -> Response:
        return JSONResponse(
            {
                "object": "list",
                "data": [
                    {"id": name, "object": "model", "created": 0, "owned_by": "gateway"}
                    for name in self.config.routes
                ],
            }
        )


def _authenticated(
    endpoint: Callable[
        [Gateway, Request, ClientConfig, AuditEvent], Awaitable[Response]
    ],
) -> Callable[[Request], Awaitable[Response]]:
    async def handle(request: Request) -> Response:
        gateway = cast(Gateway, request.app.state.gateway)
        event = AuditEvent()
        try:
            client = gateway.authenticate(request)
            if client is None:
                response: Response = _error(401, "Invalid gateway credentials.")
            else:
                event.client = client.name
                response = await endpoint(gateway, request, client, event)
            event.status = response.status_code
            response.headers["x-request-id"] = event.request_id
            return response
        finally:
            gateway.audit.append(event)

    return handle


async def _healthz(request: Request) -> Response:
    return JSONResponse({"status": "ok"})


def create_app(
    config: Config,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    breaker_clock: Callable[[], float] = monotonic,
) -> Starlette:
    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        keys = load_keys(config)
        async with httpx.AsyncClient(
            transport=transport, timeout=None, trust_env=False, follow_redirects=False
        ) as client:
            app.state.gateway = Gateway(
                config, Router(config, client, keys, breaker_clock)
            )
            yield

    return Starlette(
        lifespan=lifespan,
        routes=[
            Route(
                "/v1/chat/completions", _authenticated(Gateway.chat), methods=["POST"]
            ),
            Route("/v1/models", _authenticated(Gateway.models), methods=["GET"]),
            Route("/healthz", _healthz, methods=["GET"]),
        ],
    )
