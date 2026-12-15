"""Pending OAuth sign-ins, kept server-side in the integrations table.

A row is written when a sign-in starts and consumed (deleted) when it completes, so
a ``state`` works once. It is bound to the tenant (the key), the user and the
integration, and it expires after a short time. DynamoDB's TTL sweep is lazy, so the
expiry is also checked in the consuming write itself.

Only a hash of ``state`` is stored: the table holds nothing a reader could replay.
The PKCE verifier is stored, because the completing request needs it; it is useless
without the authorization code, which only the user's browser receives.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

#: A person signs in to the provider in another tab; ten minutes is generous.
STATE_TTL_SECONDS = 10 * 60


def _key(tenant_id: str, state: str) -> dict[str, str]:
    digest = hashlib.sha256(state.encode("utf-8")).hexdigest()
    return {"PK": f"TENANT#{tenant_id}#INTEGRATION_OAUTH_STATE#{digest}", "SK": "STATE"}


class OAuthStateStore:
    def __init__(self, table: Any | None = None, table_name: str | None = None) -> None:
        if table is not None:
            self._table = table
        else:
            if not table_name:
                raise ValueError("OAuthStateStore needs a table or a table_name")
            self._table = boto3.resource("dynamodb").Table(table_name)

    def put(
        self,
        *,
        tenant_id: str,
        state: str,
        user_id: str,
        integration_id: str,
        code_verifier: str,
        redirect_uri: str,
        now: float | None = None,
    ) -> int:
        """Store a pending sign-in; returns its expiry as epoch seconds."""
        expires_at = int((now if now is not None else time.time()) + STATE_TTL_SECONDS)
        self._table.put_item(
            Item={
                **_key(tenant_id, state),
                "user_id": user_id,
                "integration_id": integration_id,
                "code_verifier": code_verifier,
                "redirect_uri": redirect_uri,
                "expires_at": expires_at,
                # The table's TTL attribute: removes rows nobody completed.
                "ttl": expires_at + 3600,
            },
            ConditionExpression="attribute_not_exists(PK)",
        )
        return expires_at

    def consume(
        self, *, tenant_id: str, state: str, user_id: str, now: float | None = None
    ) -> dict[str, Any] | None:
        """Delete and return the pending sign-in, or ``None``.

        ``None`` for an unknown, used, expired or another user's state alike; the
        caller cannot tell them apart and neither can a guesser. The delete is
        conditional on the user and the expiry, so another user's attempt does not
        burn the real user's state.
        """
        try:
            resp = self._table.delete_item(
                Key=_key(tenant_id, state),
                ConditionExpression="attribute_exists(PK) AND user_id = :u AND expires_at > :now",
                ExpressionAttributeValues={
                    ":u": user_id,
                    ":now": int(now if now is not None else time.time()),
                },
                ReturnValues="ALL_OLD",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
        return resp.get("Attributes")
