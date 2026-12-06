from pathlib import Path

import pytest
from pydantic import ValidationError

from llm_gateway.config import Config, ConfigurationError, load_config, load_keys


def test_example_config() -> None:
    config = load_config(Path("config.example.yaml"))
    assert list(config.routes) == ["quick", "code", "long-context"]
    assert config.routes["code"] == ["large", "small"]
    assert config.max_request_bytes == 1024**2
    assert config.max_upstream_response_bytes == 8 * 1024**2


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "127.53.0.42", "[::1]"])
def test_http_allowed_for_loopback(host: str, tmp_path: Path) -> None:
    path = tmp_path / "gateway.yaml"
    sample = Path("config.example.yaml").read_text(encoding="utf-8")
    url = f"http://{host}:8080/openai/v1"
    path.write_text(sample.replace("https://small.example.com", url), encoding="utf-8")
    assert str(load_config(path).upstreams["small"].base_url) == url


@pytest.mark.parametrize(
    "host",
    [
        "small.example.com",
        "localhost.example.com",
        "126.0.0.1",
        "[::2]",
        "[::ffff:127.0.0.1]",
    ],
)
def test_http_rejected_for_non_loopback(host: str, tmp_path: Path) -> None:
    path = tmp_path / "gateway.yaml"
    sample = Path("config.example.yaml").read_text(encoding="utf-8")
    path.write_text(
        sample.replace("https://small.example.com", f"http://{host}/openai/v1"),
        encoding="utf-8",
    )
    with pytest.raises(ConfigurationError, match="upstream base_url must use HTTPS"):
        load_config(path)


@pytest.mark.parametrize("suffix", ["?query=true", "#fragment"])
def test_upstream_base_path_excludes_query_and_fragment(suffix: str) -> None:
    sample = load_config(Path("config.example.yaml")).model_dump()
    sample["upstreams"]["small"]["base_url"] = f"https://small.example.com/v1{suffix}"
    with pytest.raises(
        ValidationError, match="cannot contain credentials, a query, or a fragment"
    ):
        Config.model_validate(sample)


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
