import asyncio
import json
import math
from typing import cast

import httpx
from pydantic import SecretStr

from .config import UpstreamConfig


class UpstreamError(Exception):
    def __init__(
        self,
        status: int,
        message: str,
        *,
        retry: bool = False,
        upstream_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry = retry
        self.upstream_status = upstream_status

    @property
    def breaker_failure(self) -> bool:
        if self.upstream_status is not None and 400 <= self.upstream_status < 500:
            return self.upstream_status in (401, 403, 404, 429)
        return self.status >= 500


def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if status == 429 or status >= 500:
        raise UpstreamError(
            429 if status == 429 else 502,
            "Upstream is unavailable.",
            retry=True,
            upstream_status=status,
        )
    if 400 <= status < 500:
        raise UpstreamError(
            400 if status in (400, 422) else 502,
            "Upstream rejected the request.",
            upstream_status=status,
        )
    if not response.is_success:
        raise UpstreamError(502, "Unexpected upstream status.", upstream_status=status)


def _invalid_number(value: str) -> float:
    raise ValueError("Invalid JSON number")


def _finite_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Invalid JSON number")
    return number


async def complete(
    client: httpx.AsyncClient,
    upstream: UpstreamConfig,
    key: SecretStr,
    payload: dict[str, object],
    max_response_bytes: int,
) -> dict[str, object]:
    url = upstream.base_url
    path = (url.path or "").rstrip("/")
    suffix = "/chat/completions" if path.endswith("/v1") else "/v1/chat/completions"
    request = httpx.Request(
        "POST",
        f"{str(url).rstrip('/')}{suffix}",
        headers={
            "Authorization": f"Bearer {key.get_secret_value()}",
            "Accept-Encoding": "identity",
        },
        json={**payload, "model": upstream.model},
    )
    body = bytearray()
    try:
        async with asyncio.timeout(upstream.timeout):
            response = await client.send(request, stream=True)
            try:
                _check_status(response)
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > max_response_bytes:
                        raise UpstreamError(502, "Upstream response is too large.")
                    body.extend(chunk)
            finally:
                await response.aclose()
    except (TimeoutError, httpx.TransportError, httpx.DecodingError):
        raise UpstreamError(502, "Upstream connection failed.", retry=True) from None

    try:
        data: object = json.loads(
            body, parse_float=_finite_number, parse_constant=_invalid_number
        )
    except (ValueError, RecursionError):
        raise UpstreamError(502, "Invalid upstream JSON.") from None
    if not isinstance(data, dict):
        raise UpstreamError(502, "Invalid upstream JSON.")
    return cast(dict[str, object], data)
