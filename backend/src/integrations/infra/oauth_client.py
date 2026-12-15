"""The sign-in flow's two outbound calls: the code exchange and the account lookup.

Both go to addresses read from the integration's own secret (the token URL) or fixed
by a listed provider (the account URL). Each is checked against the SSRF rules just
before the call, and redirects are refused: a token endpoint has no reason to
redirect, and a redirect would carry the client secret or the access token to an
address the check never saw. The client secret and the tokens are never logged.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

from aws_lambda_powertools import Logger
from domain.oauth_signin import OAuthProviderError, TokenGrant
from domain.validation import InvalidTokenUrlError, validate_ssrf_url

from shared_utilities.http_client import RETRY_DISABLED, HttpClient, HttpClientConfig
from shared_utilities.http_exceptions import (
    HttpBadRequestError,
    HttpClientError,
    HttpUnauthorizedError,
)

logger = Logger(child=True)

REQUEST_TIMEOUT_SECONDS = 10

HttpFactory = Callable[[str], HttpClient]


def _http_client(url: str) -> HttpClient:
    return HttpClient(
        HttpClientConfig(
            service_name="integrations-oauth",
            base_url=url,
            timeout_seconds=REQUEST_TIMEOUT_SECONDS,
            retry_policy=RETRY_DISABLED,
            propagate_context=False,
            follow_redirects=False,
        )
    )


class HttpOAuthClient:
    def __init__(
        self,
        *,
        http_factory: HttpFactory = _http_client,
        url_check: Callable[[str], Any] = validate_ssrf_url,
    ) -> None:
        self._http = http_factory
        self._url_check = url_check

    def _checked(self, url: str) -> None:
        try:
            self._url_check(url)
        except InvalidTokenUrlError as exc:
            raise OAuthProviderError(
                "The provider address is not a public https URL", refused=False
            ) from exc

    def exchange_code(
        self,
        *,
        token_url: str,
        client_id: str,
        client_secret: str,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> TokenGrant:
        self._checked(token_url)
        body = urlencode(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": code_verifier,
            }
        )
        try:
            response = self._http(token_url).post(
                "",
                data=body,
                headers={
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
            )
            payload = response.json()
        except (HttpBadRequestError, HttpUnauthorizedError) as exc:
            # A 400 or 401 from the token endpoint is the provider saying no
            # (invalid_grant, invalid_client). Only its OAuth error code is kept.
            logger.warning(
                "Token endpoint refused the code", extra={"status": exc.upstream_status_code}
            )
            raise OAuthProviderError(
                "The provider refused the sign-in code", refused=True
            ) from None
        except (HttpClientError, ValueError):
            logger.warning("Token endpoint call failed")
            raise OAuthProviderError("The provider could not be reached", refused=False) from None
        return _grant(payload)

    def fetch_account(self, *, url: str, access_token: str) -> dict[str, Any]:
        self._checked(url)
        try:
            payload = (
                self._http(url).get("", headers={"Authorization": f"Bearer {access_token}"}).json()
            )
        except (HttpClientError, ValueError):
            logger.warning("Account lookup failed")
            raise OAuthProviderError("The provider could not be reached", refused=False) from None
        if not isinstance(payload, dict):
            raise OAuthProviderError("The provider answered unusably", refused=False)
        return payload


def _grant(payload: Any) -> TokenGrant:
    if not isinstance(payload, dict):
        raise OAuthProviderError("The provider answered unusably", refused=False)
    access = payload.get("access_token")
    expires_in = payload.get("expires_in")
    refresh = payload.get("refresh_token")
    if not isinstance(access, str) or not access:
        raise OAuthProviderError("The provider issued no access token", refused=False)
    # The real expiry, never a guess: a token with no expiry cannot be scheduled.
    if isinstance(expires_in, bool) or not isinstance(expires_in, (int, float)) or expires_in <= 0:
        raise OAuthProviderError("The provider issued no token lifetime", refused=False)
    return TokenGrant(
        access_token=access,
        refresh_token=refresh if isinstance(refresh, str) and refresh else None,
        expires_in=int(expires_in),
    )
