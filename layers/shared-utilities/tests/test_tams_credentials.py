"""TAMS credential parsing and the shared write-credential rules."""

from __future__ import annotations

from typing import Any

import pytest
from shared_utilities.tams import (
    ADMIN_SCOPE,
    READ_SCOPES,
    WEBHOOK_SCOPES,
    WRITE_SCOPES,
    TamsCredentialsError,
    TamsHttpClientConfig,
    scope_problem,
    store_host,
    tams_config_from_credentials,
    write_credential_problem,
)

SECRET = "do-not-echo-this-secret"


def _credentials(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "endpoint": "https://Store.Example.test/Prod/",
        "tokenUrl": "https://auth.example.test/oauth2/token",
        "clientId": "client-id",
        "clientSecret": SECRET,
        "scopes": ["tams-api/read", "tams-api/write"],
    }
    values.update(overrides)
    return {key: value for key, value in values.items() if value is not None}


def test_parses_a_list_of_scopes_and_strips_the_endpoint_slash():
    config = tams_config_from_credentials(_credentials())

    assert config.endpoint == "https://Store.Example.test/Prod"
    assert config.token_url == "https://auth.example.test/oauth2/token"
    assert config.scope == "tams-api/read tams-api/write"
    assert SECRET not in repr(config)


@pytest.mark.parametrize(
    "scopes",
    (
        "tams-api/read tams-api/write",
        "tams-api/read,tams-api/write",
        ["tams-api/read, tams-api/write"],
    ),
)
def test_parses_space_and_comma_separated_scopes(scopes: Any):
    assert tams_config_from_credentials(_credentials(scopes=scopes)).scope == (
        "tams-api/read tams-api/write"
    )


@pytest.mark.parametrize("field", ("endpoint", "tokenUrl", "clientId", "clientSecret", "scopes"))
def test_names_a_missing_field_without_its_value(field: str):
    credentials = _credentials()
    del credentials[field]

    with pytest.raises(TamsCredentialsError) as caught:
        tams_config_from_credentials(credentials)

    assert caught.value.field == field
    assert SECRET not in str(caught.value)


@pytest.mark.parametrize("field", ("endpoint", "tokenUrl"))
def test_names_a_url_that_is_not_https(field: str):
    with pytest.raises(TamsCredentialsError) as caught:
        tams_config_from_credentials(_credentials(**{field: "http://plain.example.test/x"}))
    assert caught.value.field == field


def test_empty_scopes_are_refused():
    with pytest.raises(TamsCredentialsError) as caught:
        tams_config_from_credentials(_credentials(scopes=" , "))
    assert caught.value.field == "scopes"


def test_store_host_lower_cases():
    assert store_host("https://Store.Example.test/Prod") == "store.example.test"
    with pytest.raises(ValueError):
        store_host("not a url")


def test_scope_problem_for_read_and_write():
    assert scope_problem(READ_SCOPES, required=READ_SCOPES, forbid_admin=False) is None
    assert scope_problem(READ_SCOPES, required=WRITE_SCOPES, forbid_admin=True) == "scope_missing"
    assert scope_problem(WRITE_SCOPES, required=WRITE_SCOPES, forbid_admin=True) is None
    assert (
        scope_problem(WRITE_SCOPES | {ADMIN_SCOPE}, required=WRITE_SCOPES, forbid_admin=True)
        == "admin_granted"
    )
    assert scope_problem({ADMIN_SCOPE}, required=READ_SCOPES, forbid_admin=False) == "scope_missing"


def _config(endpoint: str, scope: str) -> TamsHttpClientConfig:
    return TamsHttpClientConfig(
        endpoint=endpoint,
        token_url="https://auth.example.test/oauth2/token",
        client_id="c",
        client_secret="s",
        scope=scope,
    )


WRITE = "tams-api/read tams-api/write tams-api/delete"


@pytest.mark.parametrize(
    ("endpoint", "scope", "kind"),
    (
        ("https://STORE.example.test/Prod", WRITE, None),
        ("https://other.example.test/Prod", WRITE, "different_store"),
        ("https://store.example.test/Prod", "tams-api/read tams-api/write", "scope_missing"),
        ("https://store.example.test/Prod", f"{WRITE} tams-api/admin", "admin_granted"),
    ),
)
def test_write_credential_problem(endpoint: str, scope: str, kind: str | None):
    problem = write_credential_problem(
        _config(endpoint, scope), read_endpoint="https://store.example.test/Prod"
    )
    assert (problem.kind if problem else None) == kind


@pytest.mark.parametrize(
    ("scope", "kind"),
    (
        ("tams-api/read tams-api/write", None),
        (WRITE, None),
        ("tams-api/read", "scope_missing"),
        ("tams-api/write", "scope_missing"),
        ("tams-api/read tams-api/write tams-api/admin", "admin_granted"),
    ),
)
def test_webhook_purpose_needs_read_and_write_without_admin(scope: str, kind: str | None):
    problem = write_credential_problem(
        _config("https://store.example.test/Prod", scope),
        read_endpoint="https://store.example.test/Prod",
        purpose="webhook",
    )
    assert (problem.kind if problem else None) == kind


def test_webhook_purpose_still_needs_the_read_store():
    problem = write_credential_problem(
        _config("https://other.example.test/Prod", "tams-api/read tams-api/write"),
        read_endpoint="https://store.example.test/Prod",
        purpose="webhook",
    )
    assert problem is not None and problem.kind == "different_store"


def test_default_purpose_is_cut_writeback():
    config = _config("https://store.example.test/Prod", "tams-api/read tams-api/write")
    read = "https://store.example.test/Prod"

    assert write_credential_problem(config, read_endpoint=read).kind == "scope_missing"
    assert write_credential_problem(config, read_endpoint=read, purpose="write").kind == (
        "scope_missing"
    )
    assert frozenset({"tams-api/read", "tams-api/write"}) == WEBHOOK_SCOPES
    assert WEBHOOK_SCOPES < WRITE_SCOPES


def test_unknown_purpose_is_refused():
    with pytest.raises(ValueError, match="purpose"):
        write_credential_problem(
            _config("https://store.example.test/Prod", WRITE),
            read_endpoint="https://store.example.test/Prod",
            purpose="admin",  # type: ignore[arg-type]
        )
