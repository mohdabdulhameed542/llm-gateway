import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from .config import UpstreamConfig


def utc_month() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


class BudgetStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS spend (
                    client TEXT NOT NULL,
                    month TEXT NOT NULL,
                    usd TEXT NOT NULL,
                    PRIMARY KEY (client, month)
                )
                """
            )

    def spent(self, client: str, month: str) -> Decimal:
        with closing(sqlite3.connect(self.path)) as db:
            return self._spent(db, client, month)

    def charge(self, client: str, month: str, cost: Decimal) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            total = self._spent(db, client, month) + cost
            db.execute(
                """
                INSERT INTO spend (client, month, usd) VALUES (?, ?, ?)
                ON CONFLICT (client, month) DO UPDATE SET usd = excluded.usd
                """,
                (client, month, str(total)),
            )

    @staticmethod
    def _spent(db: sqlite3.Connection, client: str, month: str) -> Decimal:
        row = db.execute(
            "SELECT usd FROM spend WHERE client = ? AND month = ?", (client, month)
        ).fetchone()
        return Decimal(row[0]) if row else Decimal(0)


def estimate_tokens(characters: int) -> int:
    return (characters + 3) // 4


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int
    completion_tokens: int

    def cost(self, upstream: UpstreamConfig) -> Decimal:
        return (
            self.prompt_tokens * upstream.input_usd_per_million
            + self.completion_tokens * upstream.output_usd_per_million
        ) / 1_000_000


def measure_usage(response: dict[str, object], prompt_tokens: int) -> Usage:
    raw_usage = response.get("usage")
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    prompt = _token_count(usage.get("prompt_tokens"))
    completion = _token_count(usage.get("completion_tokens"))
    if completion is None:
        choices = response.get("choices")
        completion_chars = 0
        if isinstance(choices, list):
            for choice in choices:
                message = choice.get("message") if isinstance(choice, dict) else None
                content = message.get("content") if isinstance(message, dict) else None
                if isinstance(content, str):
                    completion_chars += len(content)
        completion = estimate_tokens(completion_chars)
    return Usage(prompt if prompt is not None else prompt_tokens, completion)


def _token_count(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**53:
        return value
    return None
