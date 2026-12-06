import os
import re
from decimal import Decimal
from ipaddress import ip_address
from pathlib import Path
from typing import Annotated, Self

import yaml
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from .guard import GuardPolicy

type Name = Annotated[
    str, Field(strict=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
]
type USD = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=6)]


class ConfigurationError(Exception):
    pass


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class ClientConfig(Settings):
    name: Name
    key_sha256: str = Field(strict=True, pattern=r"^[a-fA-F0-9]{64}$")
    monthly_budget_usd: USD


class UpstreamConfig(Settings):
    base_url: AnyHttpUrl
    key_env: str = Field(strict=True, pattern=r"^[A-Z_][A-Z0-9_]*$")
    model: str = Field(strict=True, min_length=1)
    input_usd_per_million: USD
    output_usd_per_million: USD
    timeout: float = Field(default=30.0, gt=0, allow_inf_nan=False)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, url: AnyHttpUrl) -> AnyHttpUrl:
        if any(
            part is not None
            for part in (url.username, url.password, url.query, url.fragment)
        ):
            raise PydanticCustomError(
                "upstream_base_url",
                "upstream base_url cannot contain credentials, a query, or a fragment",
            )
        if url.scheme != "https" and not _is_loopback(url.host or ""):
            raise PydanticCustomError(
                "upstream_https_required",
                "upstream base_url must use HTTPS unless the host is loopback",
            )
        return url


def _is_loopback(host: str) -> bool:
    if host in ("localhost", "[::1]"):
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    return address.version == 4 and address.is_loopback


class BreakerConfig(Settings):
    failures: int = Field(default=3, gt=0, strict=True)
    cooldown_seconds: float = Field(default=30.0, gt=0, allow_inf_nan=False)


class Config(Settings):
    clients: list[ClientConfig] = Field(min_length=1)
    upstreams: dict[Name, UpstreamConfig] = Field(min_length=1)
    routes: dict[Name, list[Name]] = Field(min_length=1)
    breaker: BreakerConfig = Field(default_factory=BreakerConfig)
    cheap_after_fraction: Decimal = Field(default=Decimal("0.8"), ge=0, le=1)
    guard: GuardPolicy = Field(default_factory=GuardPolicy)
    max_request_bytes: int = Field(default=1024**2, gt=0, strict=True)
    max_upstream_response_bytes: int = Field(default=8 * 1024**2, gt=0, strict=True)
    budget_db: Path = Path("data/budget.sqlite3")
    audit_log: Path = Path("data/audit.jsonl")

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        if len(set(client.name for client in self.clients)) != len(self.clients):
            raise ValueError("client names must be unique")
        if len(set(client.key_sha256.lower() for client in self.clients)) != len(
            self.clients
        ):
            raise ValueError("client key hashes must be unique")
        for names in self.routes.values():
            if not names or len(set(names)) != len(names):
                raise ValueError("routes must list distinct upstreams")
            if any(name not in self.upstreams for name in names):
                raise ValueError("routes must use configured upstreams")
        if self.budget_db.resolve() == self.audit_log.resolve():
            raise ValueError("budget and audit paths must differ")
        return self


def load_config(path: Path) -> Config:
    try:
        with path.open(encoding="utf-8") as stream:
            data = yaml.safe_load(stream)
        return Config.model_validate(data)
    except ValidationError as error:
        problems = ", ".join(
            sorted(
                {
                    item["msg"]
                    if item["type"] in {"upstream_base_url", "upstream_https_required"}
                    else item["type"]
                    for item in error.errors(include_input=False)
                }
            )
        )
        raise ConfigurationError(f"Invalid configuration ({problems}).") from None
    except (OSError, ValueError, yaml.YAMLError):
        raise ConfigurationError("Could not read the YAML configuration.") from None


def load_keys(config: Config) -> dict[str, SecretStr]:
    keys: dict[str, SecretStr] = {}
    for name, upstream in config.upstreams.items():
        value = os.environ.get(upstream.key_env, "")
        if not re.fullmatch(r"[!-~]+", value):
            raise ConfigurationError(f"Set a valid key in {upstream.key_env}.")
        keys[name] = SecretStr(value)
    return keys
