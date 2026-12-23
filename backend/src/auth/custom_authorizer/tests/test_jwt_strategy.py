"""Unit tests for JWT authentication strategy.

Bare imports (not ``from ..models``): the authorizer modules use bare imports
(``from models import ...``), so importing the same way keeps exception class
identity consistent (``pytest.raises`` compares identity).

The strategy resolves signing keys through ONE cached ``jwt.PyJWKClient`` per warm
container, so these tests patch ``jwt.PyJWKClient`` / ``jwt.decode`` directly. An
earlier revision resolved keys twice — a manual ``get_jwks``/``get_public_key``
lookup plus a per-request client imported as ``from jwt import PyJWKClient`` — and
its tests patched those module attributes. They no longer exist; patching them
would raise ``AttributeError`` rather than exercise anything.
"""

from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import jwt as pyjwt
import pytest

from models import AuthStrategy, InvalidTokenError, PrincipalType
from strategies.jwt_strategy import JWTStrategy


@pytest.fixture(autouse=True)
def mock_unverified_header():
    """Provide the key id normally decoded from a syntactically valid JWT."""
    with patch("jwt.get_unverified_header", return_value={"kid": "test-key-id"}):
        yield


@pytest.fixture
def jwt_strategy():
    """Create JWT strategy instance."""
    with patch.dict(
        "os.environ",
        {
            "COGNITO_USER_POOL_ID": "us-east-1_TESTPOOL",
            "COGNITO_REGION": "us-east-1",
            "AWS_REGION": "us-east-1",
        },
    ):
        return JWTStrategy()


@pytest.fixture
def valid_jwt_claims():
    """Create valid JWT claims."""
    return {
        "sub": "user-123",
        "email": "user@example.com",
        "custom:tenant_id": "tenant-456",
        "custom:permissions": "assets:read,assets:create,teams:read",
        "cognito:groups": ["editors", "reviewers"],
        "custom:teams": "team_a,team_b",
        "exp": int((datetime.utcnow() + timedelta(hours=1)).timestamp()),
        "iat": int(datetime.utcnow().timestamp()),
        "iss": "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TESTPOOL",
        "token_use": "access",
    }


@pytest.fixture
def mock_jwks():
    """Mock JWKS response."""
    return {
        "keys": [
            {
                "kid": "test-key-id",
                "kty": "RSA",
                "use": "sig",
                "n": "test-modulus",
                "e": "AQAB",
            }
        ]
    }


class TestJWTStrategy:
    """Tests for JWT authentication strategy."""

    def test_can_handle_bearer_token(self, jwt_strategy):
        """Test can_handle returns True for Bearer token."""
        headers = {"authorization": "Bearer token123"}
        assert jwt_strategy.can_handle(headers) is True

    def test_can_handle_no_auth_header(self, jwt_strategy):
        """Test can_handle returns False when no auth header."""
        headers = {}
        assert jwt_strategy.can_handle(headers) is False

    def test_can_handle_non_bearer_token(self, jwt_strategy):
        """Test can_handle returns False for non-Bearer token."""
        headers = {"authorization": "Basic dXNlcjpwYXNz"}
        assert jwt_strategy.can_handle(headers) is False

    @patch("jwt.PyJWKClient")
    def test_reuses_cached_jwks_client(self, mock_jwks_client, jwt_strategy):
        """One warm strategy reuses PyJWT's bounded JWKS cache across requests."""
        first = jwt_strategy._get_jwks_client()
        second = jwt_strategy._get_jwks_client()

        assert first is second
        mock_jwks_client.assert_called_once_with(
            "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TESTPOOL/.well-known/jwks.json",
            cache_keys=True,
            cache_jwk_set=True,
            lifespan=3600,
        )

    @pytest.mark.asyncio
    async def test_authenticate_no_token(self, jwt_strategy):
        """Test authentication fails when no token provided."""
        headers = {}

        with pytest.raises(InvalidTokenError) as exc:
            await jwt_strategy.authenticate(headers)

        assert "No Bearer token" in str(exc.value)

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_success(
        self, mock_decode, mock_jwks_client, jwt_strategy, valid_jwt_claims
    ):
        """Test successful JWT authentication."""
        # Mock JWT verification
        mock_decode.return_value = valid_jwt_claims

        # Mock JWKS client
        mock_signing_key = Mock()
        mock_signing_key.key = "mock-key"
        mock_client_instance = Mock()
        mock_client_instance.get_signing_key_from_jwt.return_value = mock_signing_key
        mock_jwks_client.return_value = mock_client_instance

        headers = {"authorization": "Bearer valid.jwt.token"}

        principal = await jwt_strategy.authenticate(headers)

        assert principal.principal_type == PrincipalType.USER
        assert principal.principal_id == "user-123"
        assert principal.tenant_id == "tenant-456"
        assert principal.email == "user@example.com"
        # Teams come from custom:teams; cognito:groups is ignored.
        assert principal.teams == ["team_a", "team_b"]
        assert not hasattr(principal, "groups")
        assert principal.auth_strategy == AuthStrategy.JWT

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_carries_the_display_name(
        self, mock_decode, mock_jwks_client, jwt_strategy, valid_jwt_claims
    ):
        """The pre-token trigger's ``name`` claim becomes the principal's display name."""
        mock_decode.return_value = {**valid_jwt_claims, "name": "Ann Smith"}
        mock_signing_key = Mock()
        mock_signing_key.key = "mock-key"
        mock_client_instance = Mock()
        mock_client_instance.get_signing_key_from_jwt.return_value = mock_signing_key
        mock_jwks_client.return_value = mock_client_instance

        principal = await jwt_strategy.authenticate({"authorization": "Bearer valid.jwt.token"})

        assert principal.display_name == "Ann Smith"

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_parses_custom_teams(
        self, mock_decode, mock_jwks_client, jwt_strategy, valid_jwt_claims
    ):
        """Test custom:teams claim is parsed into Principal.teams."""
        claims = valid_jwt_claims.copy()
        claims["custom:teams"] = "Engineering,Design,QA"
        mock_decode.return_value = claims

        mock_signing_key = Mock()
        mock_signing_key.key = "mock-key"
        mock_client_instance = Mock()
        mock_client_instance.get_signing_key_from_jwt.return_value = mock_signing_key
        mock_jwks_client.return_value = mock_client_instance

        headers = {"authorization": "Bearer valid.jwt.token"}
        principal = await jwt_strategy.authenticate(headers)

        assert principal.teams == ["Engineering", "Design", "QA"]

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_missing_teams_yields_empty_list(
        self, mock_decode, mock_jwks_client, jwt_strategy, valid_jwt_claims
    ):
        """Test absent custom:teams claim → empty teams list (not crash)."""
        claims = valid_jwt_claims.copy()
        # No custom:teams key at all
        claims.pop("custom:teams", None)
        mock_decode.return_value = claims

        mock_signing_key = Mock()
        mock_signing_key.key = "mock-key"
        mock_client_instance = Mock()
        mock_client_instance.get_signing_key_from_jwt.return_value = mock_signing_key
        mock_jwks_client.return_value = mock_client_instance

        headers = {"authorization": "Bearer valid.jwt.token"}
        principal = await jwt_strategy.authenticate(headers)

        assert principal.teams == []

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_teams_whitespace_stripped(
        self, mock_decode, mock_jwks_client, jwt_strategy, valid_jwt_claims
    ):
        """Test custom:teams with whitespace around entries is trimmed."""
        claims = valid_jwt_claims.copy()
        claims["custom:teams"] = " TeamA , TeamB , "
        mock_decode.return_value = claims

        mock_signing_key = Mock()
        mock_signing_key.key = "mock-key"
        mock_client_instance = Mock()
        mock_client_instance.get_signing_key_from_jwt.return_value = mock_signing_key
        mock_jwks_client.return_value = mock_client_instance

        headers = {"authorization": "Bearer valid.jwt.token"}
        principal = await jwt_strategy.authenticate(headers)

        assert principal.teams == ["TeamA", "TeamB"]
        assert "" not in principal.teams  # trailing comma doesn't produce empty

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_expired_token(self, mock_decode, mock_jwks_client, jwt_strategy):
        """Test authentication fails with expired token."""
        mock_decode.side_effect = pyjwt.ExpiredSignatureError("Token expired")

        headers = {"authorization": "Bearer expired.jwt.token"}

        with pytest.raises(InvalidTokenError) as exc:
            await jwt_strategy.authenticate(headers)

        assert "expired" in str(exc.value).lower()

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_invalid_signature(
        self, mock_decode, mock_jwks_client, jwt_strategy
    ):
        """Test authentication fails with invalid signature."""
        mock_decode.side_effect = pyjwt.InvalidSignatureError("Invalid signature")

        headers = {"authorization": "Bearer invalid.jwt.token"}

        with pytest.raises(InvalidTokenError) as exc:
            await jwt_strategy.authenticate(headers)

        assert "verification failed" in str(exc.value).lower()

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_wrong_token_use(
        self, mock_decode, mock_jwks_client, jwt_strategy, valid_jwt_claims
    ):
        """Test authentication fails when token_use is not 'access'."""
        claims = valid_jwt_claims.copy()
        claims["token_use"] = "id"  # ID token instead of access token
        mock_decode.return_value = claims

        mock_signing_key = Mock()
        mock_signing_key.key = "mock-key"
        mock_client_instance = Mock()
        mock_client_instance.get_signing_key_from_jwt.return_value = mock_signing_key
        mock_jwks_client.return_value = mock_client_instance

        headers = {"authorization": "Bearer id.token"}

        with pytest.raises(InvalidTokenError) as exc:
            await jwt_strategy.authenticate(headers)

        assert "not an access token" in str(exc.value).lower()

    def test_extract_bearer_token(self, jwt_strategy):
        """Test bearer token extraction."""
        headers = {"authorization": "Bearer token123"}
        token = jwt_strategy._extract_bearer_token(headers)
        assert token == "token123"

    def test_extract_bearer_token_case_insensitive(self, jwt_strategy):
        """Test bearer token extraction is case-insensitive."""
        headers = {"Authorization": "Bearer token123"}
        token = jwt_strategy._extract_bearer_token(headers)
        assert token == "token123"

    def test_extract_bearer_token_malformed(self, jwt_strategy):
        """Test bearer token extraction with malformed header."""
        headers = {"authorization": "Bearer"}
        token = jwt_strategy._extract_bearer_token(headers)
        assert token is None

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_missing_tenant_id_rejected(
        self, mock_decode, mock_jwks_client, jwt_strategy, valid_jwt_claims
    ):
        """Test authentication fails when custom:tenant_id is missing from JWT claims.

        After removing the dangerous 'default' fallback, requests without a
        tenant_id claim must be rejected with InvalidTokenError (401).
        """
        # Remove tenant_id from claims
        claims = valid_jwt_claims.copy()
        del claims["custom:tenant_id"]
        mock_decode.return_value = claims

        mock_signing_key = Mock()
        mock_signing_key.key = "mock-key"
        mock_client_instance = Mock()
        mock_client_instance.get_signing_key_from_jwt.return_value = mock_signing_key
        mock_jwks_client.return_value = mock_client_instance

        headers = {"authorization": "Bearer valid.jwt.token"}

        with patch("strategies.jwt_strategy.logger") as log:
            with pytest.raises(InvalidTokenError) as exc:
                await jwt_strategy.authenticate(headers)

        assert "custom:tenant_id" in str(exc.value)
        # A new tenant's first admin is refused until its claims exist: a warning, not a fault.
        log.warning.assert_called()
        log.error.assert_not_called()

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_authenticate_empty_tenant_id_rejected(
        self, mock_decode, mock_jwks_client, jwt_strategy, valid_jwt_claims
    ):
        """Test authentication fails when custom:tenant_id is empty string."""
        claims = valid_jwt_claims.copy()
        claims["custom:tenant_id"] = ""
        mock_decode.return_value = claims

        mock_signing_key = Mock()
        mock_signing_key.key = "mock-key"
        mock_client_instance = Mock()
        mock_client_instance.get_signing_key_from_jwt.return_value = mock_signing_key
        mock_jwks_client.return_value = mock_client_instance

        headers = {"authorization": "Bearer valid.jwt.token"}

        with pytest.raises(InvalidTokenError) as exc:
            await jwt_strategy.authenticate(headers)

        assert "custom:tenant_id" in str(exc.value)

    @pytest.mark.asyncio
    @patch("jwt.PyJWKClient")
    @patch("jwt.decode")
    async def test_missing_tenant_admitted_only_when_route_allows(
        self, mock_decode, mock_jwks_client, jwt_strategy, valid_jwt_claims
    ):
        """A tenantless token is admitted with an EMPTY tenant on a tenantless route.

        The invitation-accept bootstrap: a first-time invitee has no membership, so
        their token has no tenant claim. They are admitted with tenant_id "" (which
        matches no tenant-scoped policy) — never with a borrowed or default tenant.
        """
        claims = valid_jwt_claims.copy()
        del claims["custom:tenant_id"]
        mock_decode.return_value = claims

        mock_signing_key = Mock()
        mock_signing_key.key = "mock-key"
        mock_client_instance = Mock()
        mock_client_instance.get_signing_key_from_jwt.return_value = mock_signing_key
        mock_jwks_client.return_value = mock_client_instance

        headers = {"authorization": "Bearer valid.jwt.token"}

        principal = await jwt_strategy.authenticate(headers, allow_missing_tenant=True)
        assert principal.tenant_id == ""

        # Anything other than an explicit True keeps the rejection.
        for flag in (False, None, "true", 1):
            with pytest.raises(InvalidTokenError):
                await jwt_strategy.authenticate(headers, allow_missing_tenant=flag)
