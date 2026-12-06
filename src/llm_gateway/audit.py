import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import monotonic
from uuid import uuid4

from .budget import Usage
from .guard import Finding


@dataclass
class AuditEvent:
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    request_id: str = field(default_factory=lambda: str(uuid4()))
    started: float = field(default_factory=monotonic)
    client: str | None = None
    route: str | None = None
    upstreams_tried: list[str] = field(default_factory=list)
    upstream_error_statuses: dict[str, int] = field(default_factory=dict)
    upstream_chosen: str | None = None
    status: int = 500
    usage: Usage | None = None
    cost_usd: float = 0.0
    guard_findings: Counter[Finding] = field(default_factory=Counter)


class AuditLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8"):
            pass

    def append(self, event: AuditEvent) -> None:
        record = {
            "timestamp": event.timestamp.isoformat(),
            "request_id": event.request_id,
            "client": event.client,
            "route": event.route,
            "upstreams_tried": event.upstreams_tried,
            "upstream_error_statuses": event.upstream_error_statuses,
            "upstream_chosen": event.upstream_chosen,
            "status": event.status,
            "latency_ms": round((monotonic() - event.started) * 1000, 3),
            "prompt_tokens": event.usage.prompt_tokens if event.usage else None,
            "completion_tokens": event.usage.completion_tokens if event.usage else None,
            "cost_usd": event.cost_usd,
            "guard_findings": dict(event.guard_findings),
        }
        with self.lock, self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(record, separators=(",", ":")) + "\n")
