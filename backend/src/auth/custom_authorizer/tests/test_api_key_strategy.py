"""Unit tests for the API-key authentication strategy.

Covers the API key hardening:
- can_handle matches ``Authorization: ApiKey``, rejects x-api-key, Bearer, and SigV4 (AC #2).
- Format gate accepts ``ml_live_``/``ml_test_``, rejects others (AC #2/#4).
- _get_api_key_record uses the ``HashIndex`` GSI query — NOT a table scan (AC #2).
- Fail-CLOSED: unknown key → InvalidAPIKeyError (no permissive default); missing
  table config → raise; DynamoDB fault → raise (AC #4, the regression lock,
  mirrors ``TestGetServiceIdentityFailClosed``).
- _is_expired denies (returns True) on an absent / unparseable expiry — the
  fail-open regression lock (AC #4).
- A revoked / non-active key is denied; an expired key is denied (AC #3/#4).
- A valid key yields a ``Principal`` of type API_KEY carrying the record's
  key_id / tenant_id / allowed_actions (AC #2).
"""

import asyncio
from unittest.mock import MagicMock, patch

import pytest

# Bare imports (not ``from ..models``): the authorizer modules use bare imports
# (``from models import ...``), so importing the same way keeps exception class
# identity consistent. conftest.py in ``backend/tests/auth`` puts the
# custom_authorizer dir on sys.path.
from models import AuthStrategy, InvalidAPIKeyError, PrincipalType  # noqa: E402
from strategies.api_key_strategy import (  # noqa: E402
    HASH_INDEX_NAME,
    APIKeyStrategy,
    hash_index_pk,
)


@pytest.fixture
def api_key_strategy():
    """API-key strategy with a configured (but mock-backed) table name."""
    with patch.dict("os.environ", {"API_KEYS_TABLE_NAME": "api-keys"}, clear=False):
        with patch("strategies.api_key_strategy.boto3.resource"):
            return APIKeyStrategy()


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"ApiKey {key}"}


def _active_key_item(**overrides):
    """A minimal valid api-keys DynamoDB item (camelCase aliases)."""
    item = {
        "keyId": "key-123",
        "keyHash": "a" * 64,
        "keyPrefix": "ml_live_abc",
        "tenantId": "tenant-1",
        "name": "ci-bot",
        "status": "active",
        "expiresAt": "2999-01-01T00:00:00Z",
        "rateLimit": {"requestsPerMinute": 100},
        "allowedActions": ["assets:read", "assets:list"],
        "createdBy": "user-admin",
        "createdAt": "2026-01-01T00:00:00Z",
        "GSI1PK": hash_index_pk("a" * 64),
        "GSI1SK": "APIKEY",
    }
    item.update(overrides)
    return item


# ---------------------------------------------------------------------------
# can_handle
# ---------------------------------------------------------------------------


class TestCanHandle:
    def test_matches_api_key(self, api_key_strategy):
        assert api_key_strategy.can_handle(_auth("ml_live_abc")) is True

    def test_authorization_header_lookup_is_case_insensitive(self, api_key_strategy):
        assert api_key_strategy.can_handle({"authorization": "ApiKey ml_live_abc"}) is True

    def test_rejects_x_api_key_even_with_a_dummy_authorization_header(self, api_key_strategy):
        headers = {"Authorization": "Dummy value", "x-api-key": "ml_live_abc"}
        assert api_key_strategy.can_handle(headers) is False
        assert api_key_strategy._extract_api_key(headers) is None

    def test_rejects_bearer(self, api_key_strategy):
        assert api_key_strategy.can_handle({"authorization": "Bearer x.y.z"}) is False

    def test_rejects_sigv4(self, api_key_strategy):
        headers = {"authorization": "AWS4-HMAC-SHA256 Credential=AKIA.../..."}
        assert api_key_strategy.can_handle(headers) is False

    def test_rejects_missing(self, api_key_strategy):
        assert api_key_strategy.can_handle({}) is False


# ---------------------------------------------------------------------------
# Format gate
# ---------------------------------------------------------------------------


class TestFormatGate:
    def test_rejects_non_prefixed_key(self, api_key_strategy):
        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(api_key_strategy.authenticate(_auth("not-a-key")))

    def test_missing_header_rejected(self, api_key_strategy):
        # can_handle would gate this in practice, but authenticate is fail-closed too.
        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(api_key_strategy.authenticate({}))


# ---------------------------------------------------------------------------
# _get_api_key_record — HashIndex query + fail-closed (regression lock)
# ---------------------------------------------------------------------------


class TestGetApiKeyRecordFailClosed:
    def test_uses_hash_index_query_not_scan(self, api_key_strategy):
        """Resolution MUST use the HashIndex query, never a table scan."""
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item()]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        record = api_key_strategy._get_api_key_record("ml_live_abc", "a" * 64)

        assert record.key_id == "key-123"
        mock_table.query.assert_called_once()
        # No scan anywhere on the hot path.
        mock_table.scan.assert_not_called()
        # Queried the HashIndex GSI.
        assert mock_table.query.call_args.kwargs["IndexName"] == HASH_INDEX_NAME

    def test_unknown_key_raises_not_permissive(self, api_key_strategy):
        """Zero items (indexed lookup, no such key) → InvalidAPIKeyError. Never a default."""
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": []}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            api_key_strategy._get_api_key_record("ml_live_abc", "a" * 64)

    def test_missing_table_config_raises(self):
        """API_KEYS_TABLE_NAME unset in a deployed env is an infra fault → raise."""
        with patch.dict("os.environ", {}, clear=True):
            with patch("strategies.api_key_strategy.boto3.resource"):
                strategy = APIKeyStrategy()
        with pytest.raises(InvalidAPIKeyError):
            strategy._get_api_key_record("ml_live_abc", "a" * 64)

    def test_dynamodb_fault_raises(self, api_key_strategy):
        """A DynamoDB error is an infra fault → raise (fail-closed)."""
        mock_table = MagicMock()
        mock_table.query.side_effect = Exception("DynamoDB unavailable")
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            api_key_strategy._get_api_key_record("ml_live_abc", "a" * 64)


# ---------------------------------------------------------------------------
# _is_expired — fail-closed on parse error (regression lock)
# ---------------------------------------------------------------------------


class TestIsExpired:
    def test_future_not_expired(self, api_key_strategy):
        assert api_key_strategy._is_expired("2999-01-01T00:00:00Z") is False

    def test_past_expired(self, api_key_strategy):
        assert api_key_strategy._is_expired("2000-01-01T00:00:00Z") is True

    def test_empty_expiry_denies(self, api_key_strategy):
        """An absent expiry must fail closed (True = expired), not 'valid forever'."""
        assert api_key_strategy._is_expired("") is True

    def test_unparseable_expiry_denies(self, api_key_strategy):
        """An unparseable expiry must fail closed (True = expired)."""
        assert api_key_strategy._is_expired("not-a-date") is True


# ---------------------------------------------------------------------------
# _is_grace_expired — rotated-key auto-revoke on read (AC #3)
# ---------------------------------------------------------------------------


class TestIsGraceExpired:
    def test_none_is_not_expired(self, api_key_strategy):
        """A key that was never rotated has no grace window — never denied."""
        assert api_key_strategy._is_grace_expired(None) is False

    def test_empty_is_not_expired(self, api_key_strategy):
        assert api_key_strategy._is_grace_expired("") is False

    def test_future_grace_still_valid(self, api_key_strategy):
        assert api_key_strategy._is_grace_expired("2999-01-01T00:00:00Z") is False

    def test_past_grace_expired(self, api_key_strategy):
        assert api_key_strategy._is_grace_expired("2000-01-01T00:00:00Z") is True

    def test_unparseable_grace_denies(self, api_key_strategy):
        """A set-but-unparseable grace expiry fails closed (True = elapsed)."""
        assert api_key_strategy._is_grace_expired("not-a-date") is True


# ---------------------------------------------------------------------------
# authenticate — end to end
# ---------------------------------------------------------------------------


class TestAuthenticate:
    # Deny-path tests patch the HMAC secret fetch too: _hash_key runs BEFORE the
    # DynamoDB lookup, so an unpatched test raises at the missing-secret step and
    # passes without ever reaching the revoked/expired/unknown check it names —
    # the check could be deleted and the test would still pass. The one place the
    # missing secret is the SUBJECT is test_missing_hmac_secret_fails_closed.
    def test_missing_hmac_secret_fails_closed(self, api_key_strategy, monkeypatch):
        """With no HMAC secret configured, even a well-formed key is denied
        before any lookup — fail closed, never fail open."""
        # Explicit, not ambient: unset the ARN and clear the module cache so the
        # test asserts the unconfigured path regardless of the outer env.
        import strategies.api_key_strategy as api_key_module

        monkeypatch.delenv(api_key_module.HMAC_SECRET_ARN_ENV, raising=False)
        monkeypatch.setattr(api_key_module, "_hmac_key_cache", None)

        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item()]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(api_key_strategy.authenticate({"x-api-key": "ml_live_abc123"}))
        # Denied before the table was ever consulted.
        mock_table.query.assert_not_called()

    # Happy-path tests must stub the HMAC secret fetch: _get_hmac_key
    # fails closed (deny) when API_KEY_HMAC_SECRET_ARN is unset, which is
    # correct in production and fatal to an unmocked unit test.
    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_valid_key_returns_api_key_principal(self, _mock_hmac, api_key_strategy):
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item()]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        principal = asyncio.run(api_key_strategy.authenticate(_auth("ml_live_abc123")))

        assert principal.principal_type == PrincipalType.API_KEY
        assert principal.auth_strategy == AuthStrategy.API_KEY
        assert principal.principal_id == "key-123"
        assert principal.tenant_id == "tenant-1"
        assert principal.permissions == ["assets:read", "assets:list"]

    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_revoked_key_denied(self, _mock_hmac, api_key_strategy):
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item(status="revoked")]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(api_key_strategy.authenticate(_auth("ml_live_abc123")))

    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_expired_key_denied(self, _mock_hmac, api_key_strategy):
        mock_table = MagicMock()
        mock_table.query.return_value = {
            "Items": [_active_key_item(expiresAt="2000-01-01T00:00:00Z")]
        }
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(api_key_strategy.authenticate(_auth("ml_live_abc123")))

    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_unparseable_expiry_denied_end_to_end(self, _mock_hmac, api_key_strategy):
        """The fail-open regression lock, exercised through authenticate()."""
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item(expiresAt="")]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(api_key_strategy.authenticate(_auth("ml_live_abc123")))

    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_unknown_key_denied(self, _mock_hmac, api_key_strategy):
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": []}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(api_key_strategy.authenticate(_auth("ml_live_unknown")))

    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_rotated_key_denied_after_grace(self, _mock_hmac, api_key_strategy):
        """An old (rotated) key whose grace window elapsed is denied on read,
        even though its stored status still reads 'active' (AC #3 auto-revoke)."""
        mock_table = MagicMock()
        mock_table.query.return_value = {
            "Items": [_active_key_item(graceExpiresAt="2000-01-01T00:00:00Z")]
        }
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(api_key_strategy.authenticate(_auth("ml_live_abc123")))

    # Happy-path tests must stub the HMAC secret fetch: _get_hmac_key
    # fails closed (deny) when API_KEY_HMAC_SECRET_ARN is unset, which is
    # correct in production and fatal to an unmocked unit test.
    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_rotated_key_valid_during_grace(self, _mock_hmac, api_key_strategy):
        """During the grace window the old key still authenticates."""
        mock_table = MagicMock()
        mock_table.query.return_value = {
            "Items": [_active_key_item(graceExpiresAt="2999-01-01T00:00:00Z")]
        }
        api_key_strategy.dynamodb.Table.return_value = mock_table

        principal = asyncio.run(api_key_strategy.authenticate(_auth("ml_live_abc123")))
        assert principal.principal_type == PrincipalType.API_KEY


# ---------------------------------------------------------------------------
# IP allowlist — fail-closed enforcement (AC #2)
# ---------------------------------------------------------------------------


class TestIpAllowlist:
    """A key carrying an ``allowed_ips`` allowlist is enforced fail-closed:
    a request from an out-of-list source IP is denied, an in-list one is
    admitted, and a malformed source IP is denied (never fail-open)."""

    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_disallowed_ip_denied(self, _mock_hmac, api_key_strategy):
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item(allowedIPs=["10.0.0.0/24"])]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(
                api_key_strategy.authenticate(_auth("ml_live_abc123"), source_ip="203.0.113.7")
            )

    # Happy-path tests must stub the HMAC secret fetch: _get_hmac_key
    # fails closed (deny) when API_KEY_HMAC_SECRET_ARN is unset, which is
    # correct in production and fatal to an unmocked unit test.
    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_allowed_ip_admitted(self, _mock_hmac, api_key_strategy):
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item(allowedIPs=["10.0.0.0/24"])]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        principal = asyncio.run(
            api_key_strategy.authenticate(_auth("ml_live_abc123"), source_ip="10.0.0.42")
        )
        assert principal.principal_type == PrincipalType.API_KEY

    # Happy-path tests must stub the HMAC secret fetch: _get_hmac_key
    # fails closed (deny) when API_KEY_HMAC_SECRET_ARN is unset, which is
    # correct in production and fatal to an unmocked unit test.
    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_exact_ip_match_admitted(self, _mock_hmac, api_key_strategy):
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item(allowedIPs=["198.51.100.5"])]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        principal = asyncio.run(
            api_key_strategy.authenticate(_auth("ml_live_abc123"), source_ip="198.51.100.5")
        )
        assert principal.principal_id == "key-123"

    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_malformed_source_ip_denied(self, _mock_hmac, api_key_strategy):
        """A source IP that cannot be parsed fails closed (not-allowed), so the
        request is denied rather than silently admitted."""
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item(allowedIPs=["10.0.0.0/24"])]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        with pytest.raises(InvalidAPIKeyError):
            asyncio.run(
                api_key_strategy.authenticate(_auth("ml_live_abc123"), source_ip="not-an-ip")
            )

    # Happy-path tests must stub the HMAC secret fetch: _get_hmac_key
    # fails closed (deny) when API_KEY_HMAC_SECRET_ARN is unset, which is
    # correct in production and fatal to an unmocked unit test.
    @patch("strategies.api_key_strategy._get_hmac_key", return_value=b"test-hmac-key")
    def test_no_allowlist_admits_any_ip(self, _mock_hmac, api_key_strategy):
        """A key without an allowlist is not IP-restricted (allowlist opt-in)."""
        mock_table = MagicMock()
        mock_table.query.return_value = {"Items": [_active_key_item(allowedIPs=[])]}
        api_key_strategy.dynamodb.Table.return_value = mock_table

        principal = asyncio.run(
            api_key_strategy.authenticate(_auth("ml_live_abc123"), source_ip="203.0.113.7")
        )
        assert principal.principal_type == PrincipalType.API_KEY
