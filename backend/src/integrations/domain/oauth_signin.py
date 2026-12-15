"""OAuth 2.0 authorization-code sign-in for an integration — pure Python.

Two steps, both made by a logged-in Media Lake user who may update integrations:

1. :meth:`OAuthSignInService.start` stores a pending sign-in and returns the
   provider's authorize address, carrying ``state`` and a PKCE (S256) challenge.
2. The provider sends the browser back to a Media Lake web app page, which posts
   the ``code`` and ``state`` to :meth:`OAuthSignInService.complete`. The code is
   exchanged with the PKCE verifier, the tokens go into the integration's secret
   with their real expiry, and the signed-in provider account is recorded.

There is no unauthenticated backend address anywhere in the flow.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from aws_lambda_powertools import Logger

from .events import CredentialRotated
from .models import AuditAction, AuthMethod, IntegrationAuditRecord, IntegrationStatus
from .oauth_providers import OAuthAccount, provider_for, refresh_schedule
from .services import (
    IntegrationNotActiveError,
    IntegrationNotFoundError,
    _compute_ttl,
    invalidate_credential_cache,
)

logger = Logger(child=True)

#: The web app page the provider returns the browser to.
CALLBACK_PATH = "/integrations/oauth/callback"

# --- Errors ---


class OAuthSignInError(Exception):
    """Base of the sign-in refusals; each maps to one HTTP answer in the routes."""


class OAuthNotSupportedError(OAuthSignInError):
    """The integration does not use the authorization-code flow."""


class OAuthRedirectUriError(OAuthSignInError):
    """The redirect address is not the web app's callback page."""


class OAuthBusyError(OAuthSignInError):
    """A token refresh of this integration was still running; nothing was stored."""


class OAuthStateInvalidError(OAuthSignInError):
    """Unknown, used, expired or another user's ``state``. One answer for all four."""


class OAuthAccountMismatchError(OAuthSignInError):
    """A reconnect by another provider account than the one first connected (R3.32)."""


class OAuthProviderError(OAuthSignInError):
    """The provider refused the code, or could not be reached."""

    def __init__(self, message: str, *, refused: bool) -> None:
        super().__init__(message)
        #: ``True``: the provider answered and said no (a bad or used code).
        #: ``False``: it could not be reached or answered unusably.
        self.refused = refused


# --- Ports (implemented in ``infra/oauth_client.py``) ---


@dataclass(frozen=True, slots=True)
class TokenGrant:
    access_token: str
    #: ``None`` when the provider issued none (the integration cannot be kept alive).
    refresh_token: str | None
    expires_in: int


class OAuthTokenClient(Protocol):
    def exchange_code(
        self,
        *,
        token_url: str,
        client_id: str,
        client_secret: str,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> TokenGrant: ...

    def fetch_account(self, *, url: str, access_token: str) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class SignInStarted:
    authorize_url: str
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class SignInCompleted:
    integration_id: str
    account: OAuthAccount | None
    token_expires_at: datetime


# --- PKCE ---


def code_challenge_s256(verifier: str) -> str:
    """RFC 7636 S256: base64url of the SHA-256 of the verifier, no padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def origin_of(uri: str) -> str:
    """``scheme://host[:port]`` of an address, lower-cased; ``""`` when it has none."""
    try:
        parts = urlsplit(uri)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return ""
    if not parts.scheme or not host:
        return ""
    return f"{parts.scheme.lower()}://{host.lower()}" + (f":{port}" if port else "")


def validate_redirect_uri(
    uri: str, *, allowed_origins: Collection[str] = (), allow_localhost: bool = False
) -> str:
    """The web app's callback page: https, on this deployment's web app origin.

    The provider only redirects to addresses registered on the customer's own app, so
    that is what keeps the code safe. This is defence in depth: the host is pinned to
    ``allowed_origins`` (the deployment's own web app), so a request cannot make the
    stored value or the provider request point anywhere else. ``http`` on localhost is
    accepted only when ``allow_localhost`` is set (a development deployment).
    """
    try:
        parts = urlsplit(uri)
        host = parts.hostname or ""
    except ValueError as exc:
        raise OAuthRedirectUriError("redirectUri is not a valid URL") from exc
    local = host in ("localhost", "127.0.0.1")
    if parts.scheme != "https" and not (parts.scheme == "http" and local):
        raise OAuthRedirectUriError("redirectUri must be an https URL")
    if parts.username or parts.password or parts.query or parts.fragment or not host:
        raise OAuthRedirectUriError("redirectUri must not carry credentials, query or fragment")
    if parts.path != CALLBACK_PATH:
        raise OAuthRedirectUriError(f"redirectUri path must be {CALLBACK_PATH}")
    origin = origin_of(uri)
    pinned = {o.rstrip("/").lower() for o in allowed_origins if o}
    if origin not in pinned and not (allow_localhost and local):
        raise OAuthRedirectUriError("redirectUri is not on this deployment's web app")
    return uri


def _authorize_url(base: str, params: dict[str, str]) -> str:
    parts = urlsplit(base)
    query = [*parse_qsl(parts.query, keep_blank_values=True), *params.items()]
    return urlunsplit(parts._replace(query=urlencode(query)))


# --- Service ---


class OAuthSignInService:
    def __init__(
        self,
        *,
        repository: Any,
        secrets_gateway: Any,
        state_store: Any,
        token_client: OAuthTokenClient,
        event_publisher: Any,
        id_generator: Any,
        refresh_lock: Any,
        redirect_origins: Callable[[], Collection[str]],
        allow_localhost_redirect: bool = False,
        lock_wait_seconds: float = 10,
        conflict_error: type[Exception] = Exception,
    ) -> None:
        self.repository = repository
        self.secrets_gateway = secrets_gateway
        self.state_store = state_store
        self.token_client = token_client
        self._publish = event_publisher
        self._new_id = id_generator
        #: ``acquire(tenant, integration, wait_seconds=) -> owner | None`` and
        #: ``release(tenant, integration, owner)``: the lock the refresh worker takes.
        self._lock = refresh_lock
        self._redirect_origins = redirect_origins
        self._allow_localhost = allow_localhost_redirect
        self._lock_wait = lock_wait_seconds
        #: What ``repository.update`` raises on a version mismatch (an infra type).
        self._conflict_error = conflict_error

    # -- start ----------------------------------------------------------

    def start(
        self, ctx: Any, integration_id: str, redirect_uri: str, *, now: datetime | None = None
    ) -> SignInStarted:
        record = self._signable_record(ctx.tenant_id, integration_id)
        validate_redirect_uri(
            redirect_uri,
            allowed_origins=self._redirect_origins(),
            allow_localhost=self._allow_localhost,
        )
        credentials = self.secrets_gateway.get_secret_value(secret_arn=record["secret_arn"])
        provider = provider_for(record.get("provider"))
        authorize_url = credentials.get("authorizationUrl")
        client_id = credentials.get("clientId")
        if not authorize_url or not client_id:
            raise OAuthNotSupportedError("The integration has no client id or authorization URL")

        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)  # 86 characters: inside RFC 7636's 43..128
        expires_at = self.state_store.put(
            tenant_id=ctx.tenant_id,
            state=state,
            user_id=ctx.user_id,
            integration_id=integration_id,
            code_verifier=verifier,
            redirect_uri=redirect_uri,
            **({"now": now.timestamp()} if now else {}),
        )
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge_s256(verifier),
            "code_challenge_method": "S256",
        }
        # A known provider's scopes are fixed by the platform, not entered by a person, so
        # a sign-in always asks for the current ones: an integration made when the
        # provider asked for less gets them by reconnecting.
        scopes = " ".join(provider.scopes) if provider else str(credentials.get("scopes") or "")
        if scopes:
            params["scope"] = scopes
        return SignInStarted(
            authorize_url=_authorize_url(authorize_url, params),
            expires_at=datetime.fromtimestamp(expires_at, tz=UTC),
        )

    # -- complete -------------------------------------------------------

    def complete(
        self, ctx: Any, code: str, state: str, *, now: datetime | None = None
    ) -> SignInCompleted:
        pending = self.state_store.consume(
            tenant_id=ctx.tenant_id,
            state=state,
            user_id=ctx.user_id,
            **({"now": now.timestamp()} if now else {}),
        )
        if pending is None:
            raise OAuthStateInvalidError("The sign-in is unknown, expired or already used")

        integration_id = str(pending["integration_id"])
        record = self._signable_record(ctx.tenant_id, integration_id)
        credentials = self.secrets_gateway.get_secret_value(secret_arn=record["secret_arn"])
        provider = provider_for(record.get("provider"))

        grant = self.token_client.exchange_code(
            token_url=str(credentials.get("tokenUrl") or ""),
            client_id=str(credentials.get("clientId") or ""),
            client_secret=str(credentials.get("clientSecret") or ""),
            code=code,
            redirect_uri=str(pending["redirect_uri"]),
            code_verifier=str(pending["code_verifier"]),
        )

        account: OAuthAccount | None = None
        if provider is not None:
            payload = self.token_client.fetch_account(
                url=provider.account_url, access_token=grant.access_token
            )
            account = provider.account_from(payload)
            if account is None:
                raise OAuthProviderError(
                    "The provider did not say which account signed in", refused=False
                )
        self._refuse_other_account(record, account)

        # The refresh worker also writes this secret, and Box's refresh tokens work
        # once. Everything from here to the record update happens under its lock, on
        # what is stored now, so neither side overwrites the other's newer tokens.
        owner = self._lock.acquire(ctx.tenant_id, integration_id, wait_seconds=self._lock_wait)
        if owner is None:
            raise OAuthBusyError("A token refresh is running; try signing in again in a moment")
        try:
            record = self._signable_record(ctx.tenant_id, integration_id)
            credentials = self.secrets_gateway.get_secret_value(secret_arn=record["secret_arn"])
            self._refuse_other_account(record, account)

            now_utc = now or datetime.now(UTC)
            token_expires_at = now_utc + timedelta(seconds=grant.expires_in)
            stored = {
                **credentials,
                "accessToken": grant.access_token,
                "tokenExpiresAt": token_expires_at.isoformat(),
            }
            if grant.refresh_token:
                stored["refreshToken"] = grant.refresh_token
            if provider is not None:
                # What this sign-in asked for (see ``start``); the connection test reads it.
                stored["scopes"] = " ".join(provider.scopes)
            new_version_id, _ = self.secrets_gateway.rotate_secret(
                secret_arn=record["secret_arn"], new_credentials=stored
            )

            oauth_state: dict[str, Any] = {
                "authorizationStatus": "authorized",
                "tokenExpiresAt": token_expires_at.isoformat(),
                "tokenRefreshedAt": now_utc.isoformat(),
                "connectedAt": now_utc.isoformat(),
                "connectedBy": ctx.user_id,
            }
            if account is not None:
                oauth_state["account"] = {"id": account.id, "login": account.login}
            updates: dict[str, Any] = {"secret_version": new_version_id, "oauth_state": oauth_state}
            # Without a refresh token there is nothing for the refresher to renew.
            if grant.refresh_token:
                updates.update(refresh_schedule(token_expires_at))
            self._update_record(ctx.tenant_id, integration_id, record, updates, new_version_id)
        finally:
            self._lock.release(ctx.tenant_id, integration_id, owner)
        invalidate_credential_cache(ctx.tenant_id, integration_id)
        self._after_sign_in(ctx, integration_id, record, new_version_id, account, now_utc)
        return SignInCompleted(
            integration_id=integration_id, account=account, token_expires_at=token_expires_at
        )

    # -- helpers --------------------------------------------------------

    @staticmethod
    def _refuse_other_account(record: dict[str, Any], account: OAuthAccount | None) -> None:
        known = ((record.get("oauth_state") or {}).get("account") or {}).get("id")
        if known and account is not None and str(known) != account.id:
            raise OAuthAccountMismatchError(
                "This integration was connected by another account; "
                "sign in with the same account or create a new integration"
            )

    def _update_record(
        self,
        tenant_id: str,
        integration_id: str,
        record: dict[str, Any],
        updates: dict[str, Any],
        new_version_id: str,
    ) -> None:
        """Write the record that goes with the stored tokens.

        The tokens are already stored, so a version conflict (someone edited the
        record meanwhile) is not allowed to leave the record stale: re-read and try
        once more. If the secret itself changed hands in between (another rotation),
        these tokens are not the integration's any more and the conflict stands.
        """
        try:
            self.repository.update(
                tenant_id=tenant_id,
                integration_id=integration_id,
                updates=updates,
                expected_version=int(record.get("version", 1)),
            )
            return
        except self._conflict_error:
            logger.warning(
                "Integration changed during sign-in; retrying",
                extra={"integration_id": integration_id},
            )
        fresh = self._signable_record(tenant_id, integration_id)
        if fresh.get("secret_version") not in (record.get("secret_version"), new_version_id):
            raise self._conflict_error("The integration's credentials changed during sign-in")
        self.repository.update(
            tenant_id=tenant_id,
            integration_id=integration_id,
            updates=updates,
            expected_version=int(fresh.get("version", 1)),
        )

    def _signable_record(self, tenant_id: str, integration_id: str) -> dict[str, Any]:
        record = self.repository.get_by_id(tenant_id, integration_id)
        if record is None or record.get("status") == IntegrationStatus.DELETED.value:
            raise IntegrationNotFoundError(integration_id)
        if record.get("auth_method") != AuthMethod.OAUTH2_AUTHORIZATION_CODE.value:
            raise OAuthNotSupportedError("The integration does not use OAuth sign-in")
        if record.get("status") != IntegrationStatus.ACTIVE.value:
            raise IntegrationNotActiveError(integration_id)
        return record

    def _after_sign_in(
        self,
        ctx: Any,
        integration_id: str,
        record: dict[str, Any],
        new_version_id: str,
        account: OAuthAccount | None,
        now: datetime,
    ) -> None:
        try:
            self._publish(
                CredentialRotated(
                    tenant_id=ctx.tenant_id,
                    integration_id=integration_id,
                    previous_version=str(record.get("secret_version", "")),
                    new_version=new_version_id,
                    performed_by=ctx.user_id,
                    occurred_at=now,
                    reason="oauth_sign_in",
                )
            )
            self.repository.create_audit_record(
                IntegrationAuditRecord(
                    tenant_id=ctx.tenant_id,
                    audit_id=self._new_id(),
                    integration_id=integration_id,
                    action=AuditAction.CREDENTIAL_ROTATED,
                    performed_by=ctx.user_id,
                    result="success",
                    timestamp=now,
                    metadata={
                        "reason": "oauth_sign_in",
                        "account_id": account.id if account else None,
                        "new_version": new_version_id,
                    },
                    ttl=_compute_ttl(),
                )
            )
        except Exception:  # noqa: BLE001 - the sign-in is done; bookkeeping must not undo it
            logger.exception("Sign-in bookkeeping failed", extra={"integration_id": integration_id})
