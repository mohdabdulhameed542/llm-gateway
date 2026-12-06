from pathlib import Path

import pytest
from pydantic import ValidationError

from llm_gateway.config import Config, ConfigurationError, load_config, load_keys


def test_example_config() -> None:
    config = load_config(Path("config.example.yaml"))
    assert list(config.routes) == ["quick", "code", "long-context"]
    assert config.routes["code"] == ["large", "small"]


def test_dangling_route_reference() -> None:
    sample = load_config(Path("config.example.yaml")).model_dump()
    sample["routes"]["quick"] = ["unlisted"]
    with pytest.raises(ValidationError, match="routes must use configured upstreams"):
        Config.model_validate(sample)


def test_missing_upstream_key(monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_config(Path("config.example.yaml"))
    monkeypatch.delenv("UPSTREAM_SMALL_KEY", raising=False)
    with pytest.raises(ConfigurationError, match="UPSTREAM_SMALL_KEY"):
        load_keys(config)


def test_config_error_omits_input_values(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("unknown_field: confidential-config-value", encoding="utf-8")
    with pytest.raises(ConfigurationError) as error:
        load_config(path)
    assert "confidential-config-value" not in str(error.value)
