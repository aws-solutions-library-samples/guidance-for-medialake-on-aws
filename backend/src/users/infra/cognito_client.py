"""Cognito client for Users Service — AWS adapter.

Wraps Cognito User Pool admin operations for user lifecycle management.
All AWS SDK calls for Cognito live here per AGENTS.md conventions.
"""

import re
from datetime import datetime
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.exceptions import DependencyUnavailableError, MediaLakeError

logger = Logger(child=True)


class EmailQuotaExceededError(MediaLakeError):
    """429: the pool cannot send another email today, so this call cannot complete.

    Cognito's built-in sender allows 50 emails a day per account (a hard limit of the
    COGNITO_DEFAULT email configuration; a pool configured with SES is limited by SES
    instead). Every call that sends one — create (the invitation), re-invite and
    password reset — answers ``LimitExceededException`` once it is spent. That used to
    surface as an unmapped 500 "An internal error occurred", which reads as a bug in
    Media Lake and invites a retry that cannot succeed until the quota resets.
    """

    def __init__(self) -> None:
        super().__init__(
            "The user pool has reached its daily email limit, so the email this action "
            "sends cannot go out. Try again tomorrow, or configure the user pool to send "
            "through Amazon SES for a higher limit.",
            error_code="EMAIL_QUOTA_EXCEEDED",
            status_code=429,
        )


def _is_email_quota(error: ClientError) -> bool:
    err = error.response.get("Error", {})
    return (
        err.get("Code") == "LimitExceededException"
        and "email" in str(err.get("Message", "")).lower()
    )


def _iso(value: Any) -> str:
    """Render a Cognito timestamp as ISO-8601, or pass a string through.

    boto3 hands back ``datetime`` objects, and ``str(datetime)`` produces
    ``'2026-08-22 20:33:09.252000+00:00'`` — a space instead of the ``T``
    separator, which is NOT ISO-8601. V8 happens to parse it, so Chrome renders
    the Created column fine, but it is not a format the wire contract should be
    handing clients: ``new Date(...)`` on it is implementation-defined and
    returns ``Invalid Date`` in stricter engines (Safari), and it fails
    `datetime.fromisoformat` round-trips on the Python side too.

    Strings pass through unchanged so an already-stored value is not mangled.
    """
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


_SUB_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


class CognitoUsersClient:
    """Client for Cognito user admin operations."""

    def __init__(self, user_pool_id: str, cognito_client: Any = None) -> None:
        self.user_pool_id = user_pool_id
        self._client = cognito_client

    @property
    def client(self) -> Any:
        """Lazy-load Cognito client."""
        if self._client is None:
            import boto3

            self._client = boto3.client("cognito-idp")
        return self._client

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        """Get user from Cognito. Returns parsed attrs dict, or None ONLY when absent.

        ``None`` means Cognito said the user does not exist. Every other failure
        (throttling, access denied, an internal error) raises
        :class:`DependencyUnavailableError`: callers branch on ``None`` to decide
        that an identity is gone and clean up after it, so a transient fault read
        as "not found" turns into a destructive delete.
        """
        result = self._admin_get(user_id)
        if result is None:
            # AdminGetUser accepts a sub only for local users. A federated (SSO)
            # user's username is ``{Provider}_{id}``, so their sub misses; find the
            # username by sub, then read them by it.
            username = self._username_for_sub(user_id)
            result = self._admin_get(username) if username else None
            if result is None:
                return None
        attrs = {a["Name"]: a["Value"] for a in result.get("UserAttributes", [])}
        return {
            "sub": attrs.get("sub", user_id),
            "username": result.get("Username", user_id),
            "email": attrs.get("email", ""),
            "given_name": attrs.get("given_name"),
            "family_name": attrs.get("family_name"),
            "tenant_id": attrs.get("custom:tenant_id", ""),
            "email_verified": attrs.get("email_verified", "false") == "true",
            "user_status": result.get("UserStatus", ""),
            "enabled": result.get("Enabled", True),
            "created_at": _iso(result.get("UserCreateDate")),
            "last_modified": _iso(result.get("UserLastModifiedDate")),
            "mfa_enabled": len(result.get("MFAOptions", [])) > 0,
        }

    def _admin_get(self, username: str) -> dict[str, Any] | None:
        """AdminGetUser; ``None`` only for UserNotFound, any other fault raises."""
        try:
            return self.client.admin_get_user(UserPoolId=self.user_pool_id, Username=username)
        except self.client.exceptions.UserNotFoundException:
            return None
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            logger.warning(
                "Cognito user lookup failed", extra={"error_code": code, "error": str(e)}
            )
            raise DependencyUnavailableError("cognito") from e

    def _username_for_sub(self, sub: str) -> str | None:
        """The Cognito username of the user whose ``sub`` is ``sub``, if any.

        ``sub`` is a UUID; anything else is refused before it reaches the filter,
        which has no documented escape.
        """
        if not _SUB_RE.match(sub or ""):
            return None
        try:
            result = self.client.list_users(
                UserPoolId=self.user_pool_id, Filter=f'sub = "{sub}"', Limit=1
            )
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            logger.warning("Cognito sub lookup failed", extra={"error_code": code})
            raise DependencyUnavailableError("cognito") from e
        users = result.get("Users", [])
        return users[0].get("Username") if users else None

    def create_user(
        self,
        email: str,
        tenant_id: str,
        given_name: str | None = None,
        family_name: str | None = None,
    ) -> dict[str, Any]:
        """Create a user in Cognito. Returns user dict with sub, status, etc.

        Raises:
            ClientError: On Cognito failures (caller should handle UsernameExistsException).
        """
        attrs = [
            {"Name": "email", "Value": email},
            {"Name": "email_verified", "Value": "true"},
            {"Name": "custom:tenant_id", "Value": tenant_id},
        ]
        if given_name:
            attrs.append({"Name": "given_name", "Value": given_name})
        if family_name:
            attrs.append({"Name": "family_name", "Value": family_name})

        try:
            result = self.client.admin_create_user(
                UserPoolId=self.user_pool_id,
                Username=email,
                UserAttributes=attrs,
                DesiredDeliveryMediums=["EMAIL"],
            )
        except ClientError as e:
            if _is_email_quota(e):
                raise EmailQuotaExceededError() from e
            raise
        user = result.get("User", {})
        user_id = ""
        for attr in user.get("Attributes", []):
            if attr["Name"] == "sub":
                user_id = attr["Value"]
                break

        return {
            "user_id": user_id,
            "email": email,
            "user_status": user.get("UserStatus", "FORCE_CHANGE_PASSWORD"),
            "enabled": user.get("Enabled", True),
            "created_at": _iso(user.get("UserCreateDate")),
        }

    def delete_user(self, username: str) -> None:
        """Delete a user from Cognito."""
        self.client.admin_delete_user(
            UserPoolId=self.user_pool_id,
            Username=username,
        )

    def enable_user(self, user_id: str) -> None:
        """Enable a disabled user."""
        self.client.admin_enable_user(
            UserPoolId=self.user_pool_id,
            Username=user_id,
        )

    def disable_user(self, user_id: str) -> None:
        """Disable a user."""
        self.client.admin_disable_user(
            UserPoolId=self.user_pool_id,
            Username=user_id,
        )

    def update_user_attributes(self, user_id: str, attributes: list[dict[str, str]]) -> None:
        """Update user attributes in Cognito."""
        self.client.admin_update_user_attributes(
            UserPoolId=self.user_pool_id,
            Username=user_id,
            UserAttributes=attributes,
        )

    def reset_user_password(self, username: str) -> None:
        """Trigger password reset for a user (sends the reset code by email)."""
        try:
            self.client.admin_reset_user_password(
                UserPoolId=self.user_pool_id,
                Username=username,
            )
        except ClientError as e:
            if _is_email_quota(e):
                raise EmailQuotaExceededError() from e
            raise

    def resend_invitation(self, email: str) -> None:
        """Re-send the invitation email (fresh temporary password).

        Only valid for users still in FORCE_CHANGE_PASSWORD — Cognito's
        MessageAction=RESEND re-issues the temp password and re-fires the
        AdminCreateUser invitation email.
        """
        try:
            self.client.admin_create_user(
                UserPoolId=self.user_pool_id,
                Username=email,
                MessageAction="RESEND",
                DesiredDeliveryMediums=["EMAIL"],
            )
        except ClientError as e:
            if _is_email_quota(e):
                raise EmailQuotaExceededError() from e
            raise

    def list_users(
        self,
        limit: int = 60,
        pagination_token: str | None = None,
        email_prefix: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """List users in the pool. Returns (users, next_token).

        ``email_prefix`` narrows the list server-side with Cognito's
        ``email ^= "..."`` filter. Quotes and backslashes are rejected rather
        than escaped: ListUsers' filter grammar has no documented escape.
        """
        params: dict[str, Any] = {
            "UserPoolId": self.user_pool_id,
            "Limit": min(limit, 60),
        }
        if pagination_token:
            params["PaginationToken"] = pagination_token
        if email_prefix:
            if '"' in email_prefix or "\\" in email_prefix:
                raise ValueError("Search text may not contain quotes or backslashes")
            params["Filter"] = f'email ^= "{email_prefix}"'

        result = self.client.list_users(**params)
        users = []
        for u in result.get("Users", []):
            attrs = {a["Name"]: a["Value"] for a in u.get("Attributes", [])}
            users.append(
                {
                    "user_id": attrs.get("sub", ""),
                    "email": attrs.get("email", ""),
                    "given_name": attrs.get("given_name"),
                    "family_name": attrs.get("family_name"),
                    "tenant_id": attrs.get("custom:tenant_id", ""),
                    "user_status": u.get("UserStatus", ""),
                    "enabled": u.get("Enabled", True),
                    "created_at": _iso(u.get("UserCreateDate")),
                }
            )

        return users, result.get("PaginationToken")
