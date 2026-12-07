"""Reads a member's identity from Cognito for the users-list row.

The tenant users list hides a membership row without ``email``, and its
read-repair cannot make a freshly repaired row visible to the same request's
GSI1 query (GSI reads are eventually consistent). So when this API creates a
membership (add member, accept invitation) it stores the complete list row in
the same write, and that needs the member's identity.

The read is best-effort: a user Cognito does not know, a Cognito fault, or no
configured pool all give ``{}``, and the membership is still created with no
projection, as it was before this adapter existed. The users list's read-repair
remains the backstop for those rows.

Read-only: ``AdminGetUser``, then ``ListUsers`` filtered by ``sub`` for a
federated user, whose username is not their sub.
"""

from __future__ import annotations

import os
import re
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from shared_utilities.membership_projection import new_membership_projection_from_cognito

logger = Logger(child=True)

# A Cognito sub. Only a value of this shape is put into a ListUsers filter.
_SUB_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


class IdentityDirectory:
    """Cognito identity lookups for a membership's list row."""

    def __init__(self, user_pool_id: str, client: Any = None) -> None:
        self.user_pool_id = user_pool_id
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("cognito-idp")
        return self._client

    def new_membership_projection(self, user_id: str) -> dict[str, Any]:
        """The creation projection for ``user_id``, or ``{}`` when it cannot be read."""
        try:
            record = self._find(user_id)
        except ClientError as e:
            # Only the error code: never the event or an email.
            logger.warning(
                "Could not read the member's identity; adding without a list row",
                extra={"error_code": e.response.get("Error", {}).get("Code", "")},
            )
            return {}
        return new_membership_projection_from_cognito(record) if record else {}

    def _find(self, user_id: str) -> dict[str, Any] | None:
        try:
            return self.client.admin_get_user(UserPoolId=self.user_pool_id, Username=user_id)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "UserNotFoundException":
                raise
        # AdminGetUser accepts a sub only for local users; a federated user's
        # username is ``{Provider}_{id}``, so find them by sub instead.
        if not _SUB_RE.match(user_id):
            return None
        users = self.client.list_users(
            UserPoolId=self.user_pool_id, Filter=f'sub = "{user_id}"', Limit=1
        ).get("Users", [])
        return users[0] if users else None


def identity_directory_or_none() -> IdentityDirectory | None:
    """The directory when the user pool is configured (always, when deployed)."""
    pool_id = os.environ.get("COGNITO_USER_POOL_ID", "")
    return IdentityDirectory(pool_id) if pool_id else None


# One client per warm container; rebuilt only if the configured pool changes.
_directory: IdentityDirectory | None = None


def member_projection(user_id: str) -> dict[str, Any]:
    """The list row for a membership about to be created; ``{}`` without a directory."""
    global _directory
    if _directory is None or _directory.user_pool_id != os.environ.get("COGNITO_USER_POOL_ID", ""):
        _directory = identity_directory_or_none()
    return _directory.new_membership_projection(user_id) if _directory else {}
