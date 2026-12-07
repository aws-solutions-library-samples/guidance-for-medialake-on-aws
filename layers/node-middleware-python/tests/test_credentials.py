"""``ctx.credentials``: bindings, parsing, caching, rotation, and what never leaks."""

from __future__ import annotations

import json
import pickle
from typing import Any

import pytest
from medialake_node_core import redaction
from medialake_node_core.credentials import ENV_VAR, CredentialStore
from medialake_node_core.errors import NodeCredentialError

ARN = (
    "arn:aws:secretsmanager:us-east-1:111122223333:secret:m2-dev/tenant-a/integration/int-1-AbCdEf"
)
KEY = "live-api-key-0123456789"


def _env(**bindings: dict[str, Any]) -> dict[str, str]:
    return {ENV_VAR: json.dumps(bindings)}


def _binding(**overrides: Any) -> dict[str, Any]:
    binding = {
        "integrationId": "int-1",
        "secretArn": ARN,
        "authMethod": "api_key",
        "provider": "api-data-gov",
        "hosts": ["api.si.edu"],
    }
    binding.update(overrides)
    return binding


class _ClientError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(f"An error occurred ({code})")
        self.response = {"Error": {"Code": code}}


class FakeSecrets:
    """A Secrets Manager stand-in whose value and version can change mid-test."""

    def __init__(self, value: str = json.dumps({"apiKey": KEY}), version: str = "v1") -> None:
        self.value = value
        self.version = version
        self.calls: list[dict[str, Any]] = []
        self.failures: list[str] = []

    def get_secret_value(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        if self.failures:
            raise _ClientError(self.failures.pop(0))
        return {"SecretString": self.value, "VersionId": self.version}


def _store(
    client: FakeSecrets, env: dict[str, str] | None = None, **kwargs: Any
) -> CredentialStore:
    return CredentialStore(
        env=env if env is not None else _env(smithsonianIntegration=_binding()),
        secrets_client=client,
        sleep=lambda _s: None,
        **kwargs,
    )


class TestBindings:
    def test_unbound_optional_field_is_none(self) -> None:
        client = FakeSecrets()
        assert _store(client, env={}).optional("smithsonianIntegration") is None
        assert client.calls == []

    def test_unbound_required_field_names_the_field(self) -> None:
        with pytest.raises(NodeCredentialError, match="'integration' is not configured"):
            _store(FakeSecrets(), env={}).require("integration")

    def test_malformed_env_is_a_credential_error_not_absence(self) -> None:
        store = _store(FakeSecrets(), env={ENV_VAR: "{not json"})
        with pytest.raises(NodeCredentialError, match="malformed"):
            store.optional("smithsonianIntegration")

    def test_binding_without_an_arn_is_malformed(self) -> None:
        store = _store(FakeSecrets(), env=_env(f=_binding(secretArn="")))
        with pytest.raises(NodeCredentialError, match="malformed"):
            store.optional("f")

    def test_fields_and_bound(self) -> None:
        store = _store(FakeSecrets())
        assert store.fields == ("smithsonianIntegration",)
        assert store.bound("smithsonianIntegration")
        assert not store.bound("other")


class TestReading:
    def test_reads_awscurrent_lazily_once_per_container(self) -> None:
        client = FakeSecrets()
        first = _store(client).require("smithsonianIntegration")
        second = _store(client).require("smithsonianIntegration")
        assert first.secret == second.secret == KEY
        assert client.calls == [{"SecretId": ARN, "VersionStage": "AWSCURRENT"}]

    def test_ttl_zero_disables_the_cache(self, monkeypatch) -> None:
        monkeypatch.setenv("NODE_SECRET_CACHE_TTL_SECONDS", "0")
        client = FakeSecrets()
        _store(client).require("smithsonianIntegration")
        _store(client).require("smithsonianIntegration")
        assert len(client.calls) == 2

    @pytest.mark.parametrize(
        ("method", "stored", "secret", "username"),
        [
            ("api_key", {"apiKey": KEY, "headerName": "X-Api-Key"}, KEY, None),
            ("opaque", {"value": KEY}, KEY, None),
            ("basic_auth", {"username": "someone", "password": KEY}, KEY, "someone"),
        ],
    )
    def test_parses_the_integration_service_shapes(self, method, stored, secret, username) -> None:
        client = FakeSecrets(value=json.dumps(stored))
        cred = _store(client, env=_env(f=_binding(authMethod=method))).require("f")
        assert (cred.secret, cred.username) == (secret, username)

    def test_bare_string_secret_is_accepted_for_api_key(self) -> None:
        cred = _store(FakeSecrets(value=KEY)).require("smithsonianIntegration")
        assert cred.secret == KEY

    def test_interactive_oauth_is_refused_for_nodes(self) -> None:
        # Client credentials are supported (test_oauth2.py); the authorization-code
        # flow needs a user at a browser, which a pipeline step never has.
        client = FakeSecrets(value=json.dumps({"clientId": "a", "clientSecret": "b"}))
        store = _store(client, env=_env(f=_binding(authMethod="oauth2_authorization_code")))
        with pytest.raises(NodeCredentialError, match="not support"):
            store.require("f")

    def test_missing_key_field_is_named_without_the_value(self) -> None:
        client = FakeSecrets(value=json.dumps({"wrong": KEY}))
        with pytest.raises(NodeCredentialError) as info:
            _store(client).require("smithsonianIntegration")
        assert "'apiKey'" in str(info.value)
        assert KEY not in str(info.value)

    def test_too_short_a_value_is_refused(self) -> None:
        with pytest.raises(NodeCredentialError, match="shorter than"):
            _store(FakeSecrets(value=json.dumps({"apiKey": "abc"}))).require(
                "smithsonianIntegration"
            )


class TestFailures:
    def test_access_denied_is_retried_for_iam_propagation(self) -> None:
        client = FakeSecrets()
        client.failures = ["AccessDeniedException", "AccessDeniedException"]
        sleeps: list[float] = []
        store = CredentialStore(env=_env(f=_binding()), secrets_client=client, sleep=sleeps.append)
        assert store.require("f").secret == KEY
        assert sleeps == [1.0, 2.0]

    def test_access_denied_exhausted_says_to_redeploy(self) -> None:
        client = FakeSecrets()
        client.failures = ["AccessDeniedException"] * 4
        with pytest.raises(NodeCredentialError, match="redeploying"):
            _store(client, env=_env(f=_binding())).require("f")
        assert len(client.calls) == 4

    @pytest.mark.parametrize(
        ("code", "phrase"),
        [
            ("ResourceNotFoundException", "no longer exists"),
            ("InvalidRequestException", "has been deleted"),
            ("DecryptionFailure", "could not be decrypted"),
        ],
    )
    def test_other_failures_are_not_retried(self, code, phrase) -> None:
        client = FakeSecrets()
        client.failures = [code]
        with pytest.raises(NodeCredentialError, match=phrase) as info:
            _store(client, env=_env(f=_binding())).require("f")
        assert len(client.calls) == 1
        assert info.value.__cause__ is None

    def test_bound_but_broken_optional_raises_rather_than_returning_none(self) -> None:
        client = FakeSecrets()
        client.failures = ["ResourceNotFoundException"]
        with pytest.raises(NodeCredentialError):
            _store(client, env=_env(f=_binding())).optional("f")


class TestRotation:
    def test_refresh_returns_the_new_version(self) -> None:
        client = FakeSecrets()
        store = _store(client)
        old = store.require("smithsonianIntegration")
        client.value, client.version = json.dumps({"apiKey": "rotated-key-9876543210"}), "v2"
        fresh = store.refresh(old)
        assert fresh is not None
        assert (fresh.secret, fresh.version_id) == ("rotated-key-9876543210", "v2")
        # And the cache now holds the new value for the next store.
        assert _store(client).require("smithsonianIntegration").version_id == "v2"

    def test_refresh_returns_none_when_the_version_did_not_change(self) -> None:
        client = FakeSecrets()
        store = _store(client)
        cred = store.require("smithsonianIntegration")
        assert store.refresh(cred) is None
        assert len(client.calls) == 2

    def test_used_records_ids_and_versions_only(self) -> None:
        store = _store(FakeSecrets())
        store.require("smithsonianIntegration")
        assert store.used == [
            {"field": "smithsonianIntegration", "integration_id": "int-1", "version_id": "v1"}
        ]
        assert KEY not in json.dumps(store.used)


class TestNeverLeaks:
    def test_value_is_registered_with_the_active_redactor_even_from_cache(self) -> None:
        client = FakeSecrets()
        _store(client).require("smithsonianIntegration")  # warms the cache, no redactor
        red = redaction.activate()
        try:
            _store(client).require("smithsonianIntegration")
            assert red.scrub(KEY) == "[REDACTED:smithsonianIntegration]"
        finally:
            redaction.deactivate()
        assert len(client.calls) == 1

    def test_repr_str_and_pickle_do_not_reveal_the_value(self) -> None:
        cred = _store(FakeSecrets()).require("smithsonianIntegration")
        assert KEY not in repr(cred)
        assert KEY not in str(cred)
        assert KEY not in repr(cred.as_header("X-Api-Key"))
        with pytest.raises(TypeError):
            pickle.dumps(cred)

    def test_basic_auth_registers_the_encoded_header(self) -> None:
        client = FakeSecrets(value=json.dumps({"username": "someone", "password": KEY}))
        red = redaction.activate()
        try:
            cred = _store(client, env=_env(f=_binding(authMethod="basic_auth"))).require("f")
            _, value = cred.as_basic().header()
            assert red.scrub(value) == "Basic [REDACTED:f]"
        finally:
            redaction.deactivate()


class TestAuth:
    def test_placements(self) -> None:
        cred = _store(FakeSecrets()).require("smithsonianIntegration")
        assert cred.as_header("X-Api-Key").header() == ("X-Api-Key", KEY)
        assert cred.as_bearer().header() == ("Authorization", f"Bearer {KEY}")
        assert cred.as_query("api_key").query() == ("api_key", KEY)
        assert cred.as_query("api_key").header() is None

    def test_host_binding_is_exact(self) -> None:
        auth = _store(FakeSecrets()).require("smithsonianIntegration").as_header("X-Api-Key")
        assert auth.allows("api.si.edu")
        assert auth.allows("API.SI.EDU")
        assert not auth.allows("evil.api.si.edu")
        assert not auth.allows("si.edu")
        assert not auth.allows(None)

    def test_basic_requires_a_username(self) -> None:
        cred = _store(FakeSecrets()).require("smithsonianIntegration")
        with pytest.raises(NodeCredentialError):
            cred.as_basic()


class TestHostRules:
    """Exact hosts, ``*.domain`` patterns, and the deploy step's ``anyHost``."""

    def _auth(self, **binding: Any):
        store = _store(FakeSecrets(), env=_env(auth=_binding(**binding)))
        return store.require("auth").as_bearer()

    def test_exact_host(self) -> None:
        auth = self._auth(hosts=["api.si.edu"])
        assert auth.allows("api.si.edu") and auth.allows("API.SI.EDU")
        assert not auth.allows("api.si.edu.evil.net") and not auth.allows(None)

    def test_wildcard_pattern_excludes_the_apex_and_lookalikes(self) -> None:
        auth = self._auth(hosts=["*.example.com"])
        assert auth.allows("api.example.com") and auth.allows("a.b.example.com")
        assert not auth.allows("example.com") and not auth.allows("evil-example.com")

    def test_any_host(self) -> None:
        auth = self._auth(hosts=[], anyHost=True)
        assert auth.credential.any_host
        assert auth.allows("whatever.example.org")
        assert not auth.allows("")

    def test_any_host_is_ignored_when_hosts_are_listed(self) -> None:
        auth = self._auth(hosts=["api.si.edu"], anyHost=True)
        assert not auth.credential.any_host and not auth.allows("other.example.org")

    def test_no_hosts_and_no_flag_goes_nowhere(self) -> None:
        auth = self._auth(hosts=[])
        assert not auth.allows("api.si.edu")
