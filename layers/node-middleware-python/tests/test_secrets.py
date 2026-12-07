"""Unit tests for :func:`node_middleware.secrets.resolve_secrets`."""

from __future__ import annotations

import json

import pytest
from medialake_node_core.secrets import redact_secret_values
from node_middleware import SecretResolutionError, resolve_secrets


@pytest.fixture()
def seeded_secrets(secrets_client):
    secrets_client.create_secret(Name="api/key", SecretString="s3cret")
    secrets_client.create_secret(Name="api/url", SecretString="https://example.com")
    secrets_client.create_secret(
        Name="db/config",
        SecretString=json.dumps({"username": "u", "password": "p"}),
    )
    return secrets_client


def test_simple_string_placeholder(seeded_secrets) -> None:
    config = {"token": "{{secrets.api/key}}"}
    result = resolve_secrets(config, secrets_client=seeded_secrets)
    assert result == {"token": "s3cret"}


def test_embedded_placeholder_within_string(seeded_secrets) -> None:
    config = {"auth": "Bearer {{secrets.api/key}}"}
    result = resolve_secrets(config, secrets_client=seeded_secrets)
    assert result == {"auth": "Bearer s3cret"}


def test_nested_dict_resolution(seeded_secrets) -> None:
    config = {
        "api": {
            "key": "{{secrets.api/key}}",
            "url": "{{secrets.api/url}}",
        },
    }
    result = resolve_secrets(config, secrets_client=seeded_secrets)
    assert result["api"]["key"] == "s3cret"
    assert result["api"]["url"] == "https://example.com"


def test_list_values_are_walked(seeded_secrets) -> None:
    config = {"headers": ["X-Auth: {{secrets.api/key}}", "X-Env: prod"]}
    result = resolve_secrets(config, secrets_client=seeded_secrets)
    assert result["headers"] == ["X-Auth: s3cret", "X-Env: prod"]


def test_input_is_not_mutated(seeded_secrets) -> None:
    config = {"token": "{{secrets.api/key}}"}
    original = dict(config)
    resolve_secrets(config, secrets_client=seeded_secrets)
    assert config == original


def test_non_string_scalars_pass_through(seeded_secrets) -> None:
    config = {
        "count": 42,
        "enabled": True,
        "ratio": 1.5,
        "missing": None,
        "token": "{{secrets.api/key}}",
    }
    result = resolve_secrets(config, secrets_client=seeded_secrets)
    assert result["count"] == 42
    assert result["enabled"] is True
    assert result["ratio"] == 1.5
    assert result["missing"] is None
    assert result["token"] == "s3cret"


def test_missing_secret_raises_resolution_error(secrets_client) -> None:
    with pytest.raises(SecretResolutionError) as excinfo:
        resolve_secrets(
            {"token": "{{secrets.does-not-exist}}"},
            secrets_client=secrets_client,
        )
    assert excinfo.value.secret_name == "does-not-exist"


def test_single_fetch_per_distinct_name(seeded_secrets, monkeypatch) -> None:
    call_count = {"n": 0}
    original = seeded_secrets.get_secret_value

    def counting(**kwargs):
        call_count["n"] += 1
        return original(**kwargs)

    monkeypatch.setattr(seeded_secrets, "get_secret_value", counting)

    config = {
        "a": "{{secrets.api/key}}",
        "b": "{{secrets.api/key}}",
        "c": "{{secrets.api/url}}",
    }
    resolve_secrets(config, secrets_client=seeded_secrets)
    # Two distinct secret names → two boto calls despite three placeholders.
    assert call_count["n"] == 2


# ---------------------------------------------------------------------------
# Reference form — what may be persisted or displayed
# ---------------------------------------------------------------------------


def test_record_redactions_maps_value_to_reference(seeded_secrets) -> None:
    redactions: dict[str, str] = {}
    config = {"token": "{{secrets.api/key}}"}
    resolve_secrets(config, secrets_client=seeded_secrets, record_redactions=redactions)
    assert redactions == {"s3cret": "secret://api/key"}


def test_redact_restores_reference_form_for_exact_match(seeded_secrets) -> None:
    redactions: dict[str, str] = {}
    resolved = resolve_secrets(
        {"token": "{{secrets.api/key}}"},
        secrets_client=seeded_secrets,
        record_redactions=redactions,
    )
    assert redact_secret_values(resolved, redactions) == {"token": "secret://api/key"}


def test_redact_handles_interpolated_and_nested_values(seeded_secrets) -> None:
    redactions: dict[str, str] = {}
    resolved = resolve_secrets(
        {
            "url": "https://api?key={{secrets.api/key}}",
            "nested": {"list": ["{{secrets.api/key}}", "plain"]},
        },
        secrets_client=seeded_secrets,
        record_redactions=redactions,
    )
    redacted = redact_secret_values(resolved, redactions)
    assert redacted == {
        "url": "https://api?key=secret://api/key",
        "nested": {"list": ["secret://api/key", "plain"]},
    }
    # And the plaintext is gone from the whole document.
    assert "s3cret" not in json.dumps(redacted)


def test_redact_prefers_the_longest_secret_value() -> None:
    """A short secret that is a substring of a longer one must not mask it."""
    redactions = {"abc": "secret://short", "abcdef": "secret://long"}
    assert redact_secret_values("abcdef", redactions) == "secret://long"


def test_redact_is_a_no_op_without_redactions() -> None:
    document = {"a": ["b", 1, None]}
    assert redact_secret_values(document, {}) == document
