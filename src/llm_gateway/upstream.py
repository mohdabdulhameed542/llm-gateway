import asyncio
import math
from typing import cast

import httpx
from pydantic import SecretStr

from .config import UpstreamConfig


class UpstreamError(Exception):
    def __init__(self, status: int, message: str, *, retry: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retry = retry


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
) -> dict[str, object]:
    request = httpx.Request(
        "POST",
        f"{str(upstream.base_url).rstrip('/')}/v1/chat/completions",
        headers={"Authorization": f"Bearer {key.get_secret_value()}"},
        json={**payload, "model": upstream.model},
    )
    try:
        async with asyncio.timeout(upstream.timeout):
            response = await client.send(request)
    except (TimeoutError, httpx.TransportError, httpx.DecodingError):
        raise UpstreamError(502, "Upstream connection failed.", retry=True) from None

    status = response.status_code
    if status == 429 or status >= 500:
        raise UpstreamError(502, "Upstream is unavailable.", retry=True)
    if 400 <= status < 500:
        raise UpstreamError(status, "Upstream rejected the request.")
    if not response.is_success:
        raise UpstreamError(502, "Unexpected upstream status.")

    try:
        data: object = response.json(
            parse_float=_finite_number, parse_constant=_invalid_number
        )
    except (ValueError, RecursionError):
        raise UpstreamError(502, "Invalid upstream JSON.") from None
    if not isinstance(data, dict):
        raise UpstreamError(502, "Invalid upstream JSON.")
    return cast(dict[str, object], data)
