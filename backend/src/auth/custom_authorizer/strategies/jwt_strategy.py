"""JWT authentication strategy with Cognito JWKS validation."""

import os

import jwt
from aws_lambda_powertools import Logger

from models import (
    AuthStrategy,
    InvalidTokenError,
    JWTClaims,
    Principal,
    PrincipalType,
)
from strategies.base import BaseAuthStrategy

logger = Logger(child=True)


class JWTStrategy(BaseAuthStrategy):
    """JWT authentication strategy using Cognito User Pools."""

    def __init__(self):
        """Initialize JWT strategy."""
        super().__init__(AuthStrategy.JWT)
        self.user_pool_id = os.environ.get("COGNITO_USER_POOL_ID", "")
        self.region = os.environ.get("COGNITO_REGION", os.environ.get("AWS_REGION", "us-east-1"))
        self.issuer = f"https://cognito-idp.{self.region}.amazonaws.com/{self.user_pool_id}"
        self._jwks_client = None
        # Allowlist of Cognito app client IDs that may issue tokens for this API.
        # Prevents token reuse across services sharing the same User Pool.
        self.allowed_client_ids = set(
            filter(None, os.environ.get("COGNITO_ALLOWED_CLIENT_IDS", "").split(","))
        )

        if not self.user_pool_id:
            logger.warning("COGNITO_USER_POOL_ID not set in environment variables")

    def can_handle(self, headers: dict[str, str]) -> bool:
        """Check if request has Bearer token.

        Args:
            headers: Request headers

        Returns:
            True if Authorization header contains Bearer token
        """
        auth_header = self._get_header(headers, "Authorization")
        if not auth_header:
            return False

        parts = auth_header.split()
        return len(parts) == 2 and parts[0].lower() == "bearer"

    async def authenticate(self, headers: dict[str, str], **kwargs: dict) -> Principal:
        """Authenticate JWT token from Authorization header.

        Args:
            headers: Request headers
            **kwargs: Additional context

        Returns:
            Principal with user identity

        Raises:
            InvalidTokenError: If token is invalid or expired
        """
        logger.info("Authenticating with JWT strategy")

        # Extract token
        token = self._extract_bearer_token(headers)
        if not token:
            raise InvalidTokenError("No Bearer token found in Authorization header")

        try:
            # Decode and verify token
            claims = self._verify_token(token)

            # Extract user information
            user_id = claims.sub
            email = claims.email
            # Require tenant_id from custom:tenant_id claim — reject if missing,
            # EXCEPT on the closed set of tenantless bootstrap routes the handler
            # resolved from the method ARN (route_permissions.TENANTLESS_ROUTES).
            # There the principal carries an EMPTY tenant, so no tenant-scoped
            # policy can match it and nothing downstream can read another
            # tenant's data through it.
            tenant_id = claims.tenant_id
            if not tenant_id:
                if kwargs.get("allow_missing_tenant") is True:
                    logger.info(
                        "No tenant_id in JWT claims — admitted for tenantless bootstrap route",
                        extra={"user_id": user_id},
                    )
                    tenant_id = ""
                else:
                    logger.warning(
                        "No tenant_id in JWT claims — rejecting request "
                        "(a new tenant's first admin has none until the tenant is active)",
                        extra={"user_id": user_id},
                    )
                    raise InvalidTokenError(
                        "Access token missing custom:tenant_id claim. "
                        "User may need to re-authenticate."
                    )

            # Parse teams from custom:teams (the claim contract:
            # comma-separated, sorted team names). These are authority inputs to
            # the AVP decision — surfaced as principal parents.
            teams = []
            if claims.teams:
                teams = [t.strip() for t in claims.teams.split(",") if t.strip()]

            # Parse permissions from JWT claim
            permissions = []
            if claims.permissions:
                permissions = [p.strip() for p in claims.permissions.split(",") if p.strip()]

            # Meter this user when metering is enabled for the environment
            # (api.rate_limiting_enabled, off by default). Gateway authorizer
            # result caching is disabled by invariant; otherwise repeated calls to
            # one route would bypass this counter entirely.
            self._validate_rate_limit(user_id, {"requestsPerMinute": 1000})

            logger.info(
                "JWT authentication successful",
                extra={
                    "user_id": user_id,
                    "tenant_id": tenant_id,
                    "team_count": len(teams),
                },
            )

            return Principal(
                principal_type=PrincipalType.USER,
                principal_id=user_id,
                tenant_id=tenant_id,
                email=email,
                display_name=(claims.name or "").strip() or None,
                teams=teams,
                permissions=permissions,
                auth_strategy=AuthStrategy.JWT,
                metadata={
                    "iss": claims.iss,
                    "exp": claims.exp,
                },
            )

        except InvalidTokenError:
            # Already a decided 401 (for example a token minted before the tenant's claims
            # exist, as for a new tenant's first admin while it provisions): not a fault.
            raise

        except jwt.ExpiredSignatureError:
            logger.warning("JWT token expired")
            raise InvalidTokenError("Token has expired")

        except jwt.InvalidTokenError as e:
            logger.warning("JWT validation failed", extra={"error": str(e)})
            raise InvalidTokenError(f"Token validation failed: {str(e)}")

        except Exception as e:
            logger.error("Unexpected error during JWT authentication", extra={"error": str(e)})
            raise InvalidTokenError(f"Authentication failed: {str(e)}")

    def _get_jwks_client(self):
        """Return one cached JWKS client per warm Lambda container.

        Gateway result caching is disabled so authentication runs every request.
        Constructing PyJWKClient in ``_verify_token`` would also discard its JWKS
        cache every request and turn Cognito into a synchronous hot-path dependency.
        """
        if self._jwks_client is None:
            jwks_url = (
                f"https://cognito-idp.{self.region}.amazonaws.com/"
                f"{self.user_pool_id}/.well-known/jwks.json"
            )
            self._jwks_client = jwt.PyJWKClient(
                jwks_url,
                cache_keys=True,
                cache_jwk_set=True,
                lifespan=3600,
            )
        return self._jwks_client

    def _verify_token(self, token: str) -> JWTClaims:
        """Verify JWT token signature and claims.

        Args:
            token: JWT token string

        Returns:
            Decoded and validated JWT claims

        Raises:
            InvalidTokenError: If token is invalid
        """
        try:
            # Decode header to get kid (key ID)
            unverified_header = jwt.get_unverified_header(token)
            kid = unverified_header.get("kid")

            if not kid:
                raise InvalidTokenError("Token header missing 'kid' field")

            signing_key = self._get_jwks_client().get_signing_key_from_jwt(token)

            # Verify token
            # Note: Cognito access tokens don't have 'aud' claim,
            # so we disable audience verification
            decoded = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                issuer=self.issuer,
                options={
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_iat": True,
                    "verify_iss": True,
                    "verify_aud": False,  # Cognito access tokens don't have aud claim
                },
            )

            # Validate token_use claim
            if decoded.get("token_use") != "access":
                raise InvalidTokenError("Token is not an access token")

            # Validate client_id against allowlist (prevents token reuse across
            # services sharing the same Cognito User Pool)
            if self.allowed_client_ids:
                token_client_id = decoded.get("client_id", "")
                if token_client_id not in self.allowed_client_ids:
                    raise InvalidTokenError(
                        f"Token client_id '{token_client_id}' not in allowed clients"
                    )

            # Parse into Pydantic model for validation
            claims = JWTClaims(**decoded)

            logger.debug(
                "Token verified successfully",
                extra={"sub": claims.sub, "tenant_id": claims.tenant_id},
            )

            return claims

        except jwt.PyJWTError as e:
            logger.warning("JWT verification failed", extra={"error": str(e)})
            raise InvalidTokenError(f"Token verification failed: {str(e)}")

        except Exception as e:
            logger.error("Unexpected error during token verification", extra={"error": str(e)})
            raise InvalidTokenError(f"Token verification failed: {str(e)}")
