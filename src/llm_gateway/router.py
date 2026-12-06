from collections.abc import Callable
from time import monotonic

import httpx
from pydantic import SecretStr

from .audit import AuditEvent
from .budget import Usage
from .config import BreakerConfig, Config
from .upstream import UpstreamError, complete


class CircuitBreaker:
    def __init__(self, config: BreakerConfig, clock: Callable[[], float]) -> None:
        self.config = config
        self.clock = clock
        self.failures = 0
        self.retry_at: float | None = None
        self.probing = False
        self.generation = 0

    def acquire(self) -> int | None:
        if self.retry_at is not None:
            if self.probing or self.clock() < self.retry_at:
                return None
            self.probing = True
        return self.generation

    def finish(self, ticket: int, failed: bool | None) -> None:
        if ticket != self.generation:
            return
        was_probe = self.probing
        self.probing = False
        if failed is None:
            return
        if failed:
            self.failures += 1
            if was_probe or self.failures >= self.config.failures:
                self.retry_at = self.clock() + self.config.cooldown_seconds
                self.generation += 1
        else:
            self.failures = 0
            self.retry_at = None
            if was_probe:
                self.generation += 1


class Router:
    def __init__(
        self,
        config: Config,
        client: httpx.AsyncClient,
        keys: dict[str, SecretStr],
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self.config = config
        self.client = client
        self.keys = keys
        self.breakers = {
            name: CircuitBreaker(config.breaker, clock) for name in config.upstreams
        }

    async def complete(
        self,
        route: str,
        payload: dict[str, object],
        estimate: Usage,
        prefer_cheaper: bool,
        event: AuditEvent,
    ) -> dict[str, object]:
        names = self.config.routes[route]
        if prefer_cheaper:
            names = sorted(
                names, key=lambda name: estimate.cost(self.config.upstreams[name])
            )
        last_error: UpstreamError | None = None
        for name in names:
            breaker = self.breakers[name]
            ticket = breaker.acquire()
            if ticket is None:
                continue

            event.upstreams_tried.append(name)
            failed = None
            try:
                data = await complete(
                    self.client,
                    self.config.upstreams[name],
                    self.keys[name],
                    payload,
                    self.config.max_upstream_response_bytes,
                )
            except UpstreamError as error:
                if error.upstream_status is not None:
                    event.upstream_error_statuses[name] = error.upstream_status
                failed = error.breaker_failure
                if not error.retry:
                    raise
                last_error = error
            else:
                failed = False
                event.upstream_chosen = name
                return data
            finally:
                breaker.finish(ticket, failed)
        if last_error is not None:
            raise last_error
        raise UpstreamError(503, "No upstream is available.")
