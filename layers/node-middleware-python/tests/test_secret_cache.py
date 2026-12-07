"""Warm-container caching for ``{{secrets.*}}`` resolution.

``resolve_secrets`` memoised per CALL, so a node that runs once per object paid a
``GetSecretValue`` on every invocation — latency on every step and a throttling
risk on a large fan-out. Values are now cached at module level for 15 minutes.

The properties worth pinning are the ones that make that trade safe:

* a warm container reuses the value (the point);
* redaction recording still happens on a cache HIT, or a cached secret would be
  persisted in plaintext;
* failures are never cached;
* the TTL expires, and can be disabled per node.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core.secrets import (
    SecretResolutionError,
    clear_secret_cache,
    resolve_secrets,
    secret_reference,
)


@pytest.fixture(autouse=True)
def _clean_cache():
    """Module-level cache must not leak between tests."""
    clear_secret_cache()
    yield
    clear_secret_cache()


def _client(value: str = "s3cr3t") -> MagicMock:
    client = MagicMock()
    client.get_secret_value.return_value = {"SecretString": value}
    return client


class TestWarmContainerCache:
    def test_second_call_does_not_refetch(self):
        client = _client()
        cfg = {"token": "{{secrets.tmdb}}"}

        first = resolve_secrets(cfg, secrets_client=client)
        second = resolve_secrets(cfg, secrets_client=client)

        assert first["token"] == "s3cr3t"
        assert second["token"] == "s3cr3t"
        client.get_secret_value.assert_called_once()

    def test_distinct_secrets_are_cached_independently(self):
        client = MagicMock()
        client.get_secret_value.side_effect = [
            {"SecretString": "a-value"},
            {"SecretString": "b-value"},
        ]

        out = resolve_secrets({"a": "{{secrets.a}}", "b": "{{secrets.b}}"}, secrets_client=client)
        again = resolve_secrets({"a": "{{secrets.a}}", "b": "{{secrets.b}}"}, secrets_client=client)

        assert out == {"a": "a-value", "b": "b-value"}
        assert again == {"a": "a-value", "b": "b-value"}
        assert client.get_secret_value.call_count == 2

    def test_clear_cache_forces_a_refetch(self):
        client = _client()
        resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)

        clear_secret_cache()
        resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)

        assert client.get_secret_value.call_count == 2


class TestRedactionSurvivesCaching:
    """A cache hit that skipped redaction would leak plaintext into a stored config."""

    def test_redactions_recorded_on_cache_hit(self):
        client = _client("live-token")
        resolve_secrets({"t": "{{secrets.tmdb}}"}, secrets_client=client)

        redactions: dict[str, str] = {}
        resolve_secrets(
            {"t": "{{secrets.tmdb}}"},
            secrets_client=client,
            record_redactions=redactions,
        )

        assert redactions == {"live-token": secret_reference("tmdb")}
        client.get_secret_value.assert_called_once()


class TestFailuresAreNotCached:
    def test_error_is_not_remembered(self):
        client = MagicMock()
        client.get_secret_value.side_effect = [
            RuntimeError("throttled"),
            {"SecretString": "recovered"},
        ]

        with pytest.raises(SecretResolutionError):
            resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)

        # A transient throttle must not be cached for the whole TTL.
        out = resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)
        assert out["t"] == "recovered"

    def test_binary_secret_is_not_cached(self):
        client = MagicMock()
        client.get_secret_value.side_effect = [
            {"SecretBinary": b"nope"},
            {"SecretString": "text-now"},
        ]

        with pytest.raises(SecretResolutionError):
            resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)

        assert resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)["t"] == "text-now"


class TestTtlBehaviour:
    def test_expired_entry_is_refetched(self, monkeypatch):
        monkeypatch.setenv("NODE_SECRET_CACHE_TTL_SECONDS", "30")
        client = _client()

        import medialake_node_core.secrets as secrets_mod

        now = [1000.0]
        monkeypatch.setattr(secrets_mod.time, "monotonic", lambda: now[0])

        resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)
        now[0] += 31  # past the TTL
        resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)

        assert client.get_secret_value.call_count == 2

    def test_ttl_zero_disables_caching(self, monkeypatch):
        """Escape hatch for a node that must never serve a stale credential."""
        monkeypatch.setenv("NODE_SECRET_CACHE_TTL_SECONDS", "0")
        client = _client()

        resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)
        resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)

        assert client.get_secret_value.call_count == 2

    def test_malformed_ttl_falls_back_to_the_default(self, monkeypatch):
        monkeypatch.setenv("NODE_SECRET_CACHE_TTL_SECONDS", "not-a-number")
        client = _client()

        resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)
        resolve_secrets({"t": "{{secrets.x}}"}, secrets_client=client)

        # Default window applies, so the second call is served from cache.
        client.get_secret_value.assert_called_once()
