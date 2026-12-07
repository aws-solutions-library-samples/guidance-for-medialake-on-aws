"""The signed-in user's Cognito account facts, for the profile and account routes.

One adapter instead of a copy in each route module. Two things it gets right that
the copies did not:

* **MFA.** ``MFAOptions`` is a legacy field that reports SMS MFA only. This pool
  offers TOTP only, so ``len(MFAOptions) > 0`` was false for every user, including
  those with TOTP on. ``UserMFASettingList`` lists every active factor
  (``SOFTWARE_TOKEN_MFA``, ``SMS_MFA``, ``EMAIL_OTP``) and ``PreferredMfaSetting``
  names the preferred one.
* **No invented facts.** ``UserLastModifiedDate`` is when the user record last
  changed, not a sign-in, so it is not reported as a last login. Cognito's
  ``Enabled`` flag decides whether the account is disabled.

A Cognito failure propagates: reporting "MFA off" because the lookup failed is a
security page telling the user something false.

The token's user id is the Cognito ``sub``. AdminGetUser accepts a sub as the
username only for local users; a federated (SSO) user's username is
``{Provider}_{id}``, so the username is looked up by sub when the first read
misses (as ``CognitoUsersClient.get_user`` does).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import boto3
from botocore.exceptions import ClientError

_cognito: Any | None = None

#: A Cognito sub is a UUID; anything else never reaches the ListUsers filter.
_SUB_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


def cognito_client() -> Any:
    """The container's Cognito Identity Provider client (lazy)."""
    global _cognito
    if _cognito is None:
        _cognito = boto3.client("cognito-idp")
    return _cognito


@dataclass(frozen=True)
class AccountFacts:
    email: str | None
    email_verified: bool
    created_at: datetime | None
    enabled: bool
    mfa_enabled: bool
    mfa_type: str | None


def get_account_facts(user_id: str) -> AccountFacts | None:
    """The user's account facts, or None when no user pool is configured."""
    pool_id = os.environ.get("COGNITO_USER_POOL_ID", "")
    if not pool_id:
        return None
    response = _admin_get_user(pool_id, user_id)
    if response is None:
        return None
    attrs = {a["Name"]: a["Value"] for a in response.get("UserAttributes", [])}
    factors = list(response.get("UserMFASettingList") or [])
    preferred = response.get("PreferredMfaSetting") or None
    return AccountFacts(
        email=attrs.get("email") or None,
        email_verified=attrs.get("email_verified", "false") == "true",
        created_at=response.get("UserCreateDate"),
        enabled=bool(response.get("Enabled", True)),
        mfa_enabled=bool(factors),
        mfa_type=preferred or (factors[0] if factors else None),
    )


def _is_not_found(exc: Exception) -> bool:
    return (
        isinstance(exc, ClientError)
        and exc.response.get("Error", {}).get("Code") == "UserNotFoundException"
    ) or type(exc).__name__ == "UserNotFoundException"


def _get(client: Any, pool_id: str, username: str) -> dict[str, Any] | None:
    """AdminGetUser; None only when the user does not exist, any other error raises."""
    try:
        return client.admin_get_user(UserPoolId=pool_id, Username=username)
    except Exception as exc:
        if _is_not_found(exc):
            return None
        raise


def _admin_get_user(pool_id: str, user_id: str) -> dict[str, Any] | None:
    """The user's AdminGetUser record, or None when Cognito has no such user."""
    client = cognito_client()
    response = _get(client, pool_id, user_id)
    if response is not None or not _SUB_RE.match(user_id or ""):
        return response
    users = client.list_users(UserPoolId=pool_id, Filter=f'sub = "{user_id}"', Limit=1).get(
        "Users", []
    )
    return _get(client, pool_id, users[0]["Username"]) if users else None
