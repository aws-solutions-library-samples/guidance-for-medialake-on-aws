"""Base authentication strategy interface."""

from abc import ABC, abstractmethod

from aws_lambda_powertools import Logger

from models import AuthStrategy, Principal

logger = Logger(child=True)


class BaseAuthStrategy(ABC):
    """Base class for authentication strategies."""

    def __init__(self, strategy_type: AuthStrategy):
        """Initialize strategy.

        Args:
            strategy_type: The authentication strategy type
        """
        self.strategy_type = strategy_type
        self.logger = logger

    @abstractmethod
    async def authenticate(self, headers: dict[str, str], **kwargs: dict) -> Principal:
        """Authenticate the request and return principal.

        Args:
            headers: Request headers
            **kwargs: Additional context (e.g., source IP, request context)

        Returns:
            Principal object with identity information

        Raises:
            AuthError: If authentication fails
        """
        pass

    @abstractmethod
    def can_handle(self, headers: dict[str, str]) -> bool:
        """Check if this strategy can handle the request.

        Args:
            headers: Request headers

        Returns:
            True if this strategy can handle the request
        """
        pass

    def _get_header(self, headers: dict[str, str], key: str) -> str | None:
        """Get header value case-insensitively.

        Args:
            headers: Request headers
            key: Header key to look up

        Returns:
            Header value if found, None otherwise
        """
        # API Gateway normalizes headers to lowercase
        headers_lower = {k.lower(): v for k, v in headers.items()}
        return headers_lower.get(key.lower())

    def _extract_bearer_token(self, headers: dict[str, str]) -> str | None:
        """Extract Bearer token from Authorization header.

        Args:
            headers: Request headers

        Returns:
            Token string without 'Bearer ' prefix, or None
        """
        auth_header = self._get_header(headers, "Authorization")
        if not auth_header:
            return None

        parts = auth_header.split()
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return None

        return parts[1]

    def _validate_rate_limit(self, principal_id: str, rate_limit: dict[str, int]) -> None:
        """Meter this request against the principal's limit.

        The counter is shared through DynamoDB rather than held in memory: Lambda
        gives each container its own memory and discards it on scale-in, so a
        per-container counter is reset by the very burst it exists to limit.

        ``principal_id`` is namespaced with the strategy type so that a user sub,
        a service id and an API-key id cannot collide on one counter — they have
        different limits, and sharing a bucket would meter them against whichever
        limit happened to be checked.

        Fails OPEN: a limiter outage allows the request rather than denying it. See
        ``rate_limiter`` for why that is the right direction here.

        Args:
            principal_id: Identity to meter.
            rate_limit: Limit config; ``requestsPerMinute`` is read.

        Raises:
            RateLimitError: If the principal exceeded its limit in this window.
        """
        from models import RateLimitError
        from rate_limiter import WINDOW_SECONDS, check

        limit = rate_limit.get("requestsPerMinute", 0)
        allowed, count = check(f"{self.strategy_type.value}:{principal_id}", limit)
        if not allowed:
            logger.warning(
                "Rate limit exceeded",
                extra={
                    "principal_id": principal_id,
                    "strategy": self.strategy_type.value,
                    "limit": limit,
                    "count": count,
                },
            )
            raise RateLimitError(
                f"Rate limit exceeded: {count} requests in the current window "
                f"(limit {limit}/{WINDOW_SECONDS}s)",
                retry_after=WINDOW_SECONDS,
            )
