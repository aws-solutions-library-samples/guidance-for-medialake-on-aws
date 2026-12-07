"""Cognito client-credentials authentication for the TAMS API."""

from __future__ import annotations

import base64
import binascii
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock
from typing import Protocol
from urllib.parse import urlencode, urlsplit

from shared_utilities.http_client import HttpClient, HttpClientConfig


class TamsAuthenticationError(ValueError):
    """The token endpoint returned an unusable OAuth response."""


class AccessTokenProvider(Protocol):
    """Internal token-provider boundary used by the HTTP client."""

    def access_token(self) -> str:
        """Return a cached or newly acquired bearer token."""
        ...

    def invalidate(self, token: str) -> None:
        """Invalidate ``token`` if it is still the cached token."""
        ...


@dataclass(frozen=True, slots=True)
class TokenGrant:
    """One token response: the token, its lifetime and the scopes it was granted.

    ``granted_scopes`` come from the access token's ``scope`` claim, else the response's
    ``scope`` field, else the requested scopes (RFC 6749 section 5.1: an omitted ``scope``
    means the requested one was granted). The claim is read, never verified: callers only
    report and compare it, and the store enforces it.
    """

    access_token: str = field(repr=False)
    expires_in: float
    granted_scopes: frozenset[str]


class StaticTokenProvider:
    """An :class:`AccessTokenProvider` for one token already fetched.

    After :meth:`invalidate` the token is spent and :meth:`access_token` raises, so a
    :class:`~shared_utilities.tams.http.TamsHttpClient` answering a 401 makes no second
    request with the same refused token.
    """

    def __init__(self, token: str) -> None:
        if not token:
            raise ValueError("token cannot be empty")
        self._token: str | None = token

    def access_token(self) -> str:
        if self._token is None:
            raise TamsAuthenticationError("the store refused the token")
        return self._token

    def invalidate(self, token: str) -> None:
        if self._token == token:
            self._token = None


def _scope_tokens(value: object) -> frozenset[str] | None:
    if not isinstance(value, str):
        return None
    return frozenset(token for token in value.split() if token)


def _claimed_scopes(token: str) -> frozenset[str] | None:
    """The ``scope`` claim of a JWT access token, or ``None`` when it has none."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except (binascii.Error, ValueError):
        return None
    if not isinstance(claims, dict):
        return None
    return _scope_tokens(claims.get("scope"))


@dataclass(frozen=True, slots=True)
class _CachedToken:
    value: str = field(repr=False)
    refresh_at: float


class CognitoTokenProvider:
    """Acquire and safely cache Cognito client-credentials access tokens."""

    def __init__(
        self,
        *,
        token_url: str,
        client_id: str,
        client_secret: str,
        scope: str,
        refresh_skew_seconds: float = 60,
        timeout_seconds: int = 10,
        http_client: HttpClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        parsed_token_url = urlsplit(token_url)
        try:
            _ = parsed_token_url.port
        except ValueError as exc:
            raise ValueError("token_url has an invalid port") from exc
        if (
            parsed_token_url.scheme != "https"
            or not parsed_token_url.hostname
            or parsed_token_url.username is not None
            or parsed_token_url.password is not None
            or parsed_token_url.query
            or parsed_token_url.fragment
        ):
            raise ValueError(
                "token_url must be an https URL without credentials, query, or fragment"
            )
        if not client_id:
            raise ValueError("client_id cannot be empty")
        if not client_secret:
            raise ValueError("client_secret cannot be empty")
        if not scope.strip():
            raise ValueError("scope cannot be empty")
        if refresh_skew_seconds < 0:
            raise ValueError("refresh_skew_seconds cannot be negative")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")

        self._client_id = client_id
        self._client_secret = client_secret
        self._scope = scope
        self._refresh_skew_seconds = refresh_skew_seconds
        self._clock = clock
        self._http = http_client or HttpClient(
            HttpClientConfig(
                service_name="tams-cognito",
                base_url=token_url,
                timeout_seconds=timeout_seconds,
                propagate_context=False,
            )
        )
        self._cached: _CachedToken | None = None
        self._lock = Lock()

    def access_token(self) -> str:
        """Return the cached token until its refresh margin is reached."""
        with self._lock:
            now = self._clock()
            if self._cached is not None and now < self._cached.refresh_at:
                return self._cached.value

            token, expires_in = self._request_token()
            skew = min(self._refresh_skew_seconds, expires_in / 2)
            self._cached = _CachedToken(
                value=token,
                refresh_at=now + expires_in - skew,
            )
            return token

    def invalidate(self, token: str) -> None:
        """Discard only the rejected token, preserving a concurrent refresh."""
        with self._lock:
            if self._cached is not None and self._cached.value == token:
                self._cached = None

    def _request_token(self) -> tuple[str, float]:
        grant = self.fetch_grant()
        return grant.access_token, grant.expires_in

    def fetch_grant(self) -> TokenGrant:
        """Request a token now, bypassing the cache, and report what was granted."""
        credentials = f"{self._client_id}:{self._client_secret}".encode()
        authorization = base64.b64encode(credentials).decode("ascii")
        fields = {"grant_type": "client_credentials"}
        fields["scope"] = self._scope

        response = self._http.post(
            "",
            data=urlencode(fields),
            headers={
                "Authorization": f"Basic {authorization}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        payload = response.json()
        if not isinstance(payload, dict):
            raise TamsAuthenticationError("token response must be a JSON object")

        token = payload.get("access_token")
        token_type = payload.get("token_type")
        expires_in = payload.get("expires_in")
        if not isinstance(token, str) or not token:
            raise TamsAuthenticationError("token response has no access_token")
        if not isinstance(token_type, str) or token_type.casefold() != "bearer":
            raise TamsAuthenticationError("token response has an unsupported token_type")
        if (
            isinstance(expires_in, bool)
            or not isinstance(expires_in, (int, float))
            or expires_in <= 0
        ):
            raise TamsAuthenticationError("token response has an invalid expires_in")
        granted = (
            _claimed_scopes(token)
            or _scope_tokens(payload.get("scope"))
            or frozenset(self._scope.split())
        )
        return TokenGrant(access_token=token, expires_in=float(expires_in), granted_scopes=granted)
