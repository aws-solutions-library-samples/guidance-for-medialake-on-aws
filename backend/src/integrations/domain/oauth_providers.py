"""OAuth 2.0 authorization-code providers with built-in defaults — pure Python.

A provider listed here needs only a client id and secret from the person: its
authorize and token addresses and its scopes are fixed defaults, written into the
stored credential at create time, so every later reader (the sign-in service, the
refresh worker) sees one shape whether or not the provider is listed.

A provider that is NOT listed still works with the generic
``oauth2_authorization_code`` schema (the person types both URLs) and has no
"signed-in account" check.

Add a provider: one entry in :data:`PROVIDERS`. Nothing else names a provider.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

#: How long before a token's expiry the scheduler queues it and the worker refreshes
#: it. One value for both, so a queued token is always due when the worker looks.
TOKEN_REFRESH_LEAD_SECONDS = 10 * 60


#: The refresh schedule is a sparse index on the integrations table (GSI4): an
#: integration is in it only while it holds a token the refresher must renew, keyed
#: by when that token is due. One partition for every tenant on purpose: the
#: scheduler is a platform job, and the index holds one row per signed-in integration.
REFRESH_SCHEDULE_PK = "OAUTH_REFRESH"
REFRESH_SCHEDULE_ATTRIBUTES = ("GSI4PK", "GSI4SK")


def refresh_schedule(token_expires_at: datetime) -> dict[str, str]:
    """The index attributes that put an integration in the refresh schedule."""
    return {
        "GSI4PK": REFRESH_SCHEDULE_PK,
        "GSI4SK": token_expires_at.astimezone(UTC).strftime(SCHEDULE_TIME_FORMAT),
    }


#: Fixed width and always UTC, so the index sorts the way the times do.
SCHEDULE_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


@dataclass(frozen=True, slots=True)
class OAuthAccount:
    """The provider account that signed in. Both fields are non-secret."""

    id: str
    login: str


def _box_account(payload: Mapping[str, Any]) -> OAuthAccount | None:
    """``GET /2.0/users/me``: ``id`` is a string in Box's API, ``login`` the email."""
    account_id = payload.get("id")
    login = payload.get("login")
    if account_id in (None, "") or not isinstance(login, str) or not login:
        return None
    return OAuthAccount(id=str(account_id), login=login)


@dataclass(frozen=True, slots=True)
class OAuthProvider:
    name: str
    authorize_url: str
    token_url: str
    #: Requested at sign-in; stored in the credential as the ``scopes`` string.
    scopes: tuple[str, ...]
    #: The call that names the signed-in account, made with the new access token.
    account_url: str
    account_from: Callable[[Mapping[str, Any]], OAuthAccount | None]
    #: Secret fields the person may add beyond the client id and secret.
    extra_fields: tuple[str, ...] = ()

    def defaults(self) -> dict[str, str]:
        """The fixed credential fields the person does not type."""
        return {
            "authorizationUrl": self.authorize_url,
            "tokenUrl": self.token_url,
            "scopes": " ".join(self.scopes),
        }


#: Box: download files and manage webhooks (R2.19). Box lets a token DOWNLOAD content only
#: with ``root_readwrite`` ("Read and write all files and folders"; Box's scopes guide:
#: "Necessary to download files and folders"): a ``root_readonly`` token lists and reads
#: metadata but answers 403 ``access_denied_insufficient_permissions`` to a download.
#: ``manage_webhook`` is "manage webhooks". The connector never writes to Box.
BOX = OAuthProvider(
    name="box",
    authorize_url="https://account.box.com/api/oauth2/authorize",
    token_url="https://api.box.com/oauth2/token",
    scopes=("root_readwrite", "manage_webhook"),
    account_url="https://api.box.com/2.0/users/me",
    account_from=_box_account,
    # The two signing keys of the Box app's webhook (R2.18). Empty: webhooks stay off.
    extra_fields=("webhookSigningKeyPrimary", "webhookSigningKeySecondary"),
)

PROVIDERS: dict[str, OAuthProvider] = {BOX.name: BOX}


def provider_for(provider: str | None) -> OAuthProvider | None:
    """The listed provider named ``provider`` (case-folded), or ``None``."""
    return PROVIDERS.get((provider or "").strip().casefold())
