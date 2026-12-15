"""The per-integration token lock, shared by the refresh worker and the sign-in.

Both write the integration's secret (the access token and, for Box, the single-use
refresh token). Taking this one lock around that write keeps them in order: a refresh
that starts after a sign-in re-reads what the sign-in stored, and a sign-in waits for
a refresh in flight instead of being overwritten by it.

The lock is two attributes on the integration's record (a conditional write, a short
TTL so a crashed holder frees itself). It does not touch the record's ``version``.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

LOCK_TTL_SECONDS = 30
_UNTIL = "refresh_lock_until"
_OWNER = "refresh_lock_owner"


def _key(tenant_id: str, integration_id: str) -> dict[str, str]:
    return {"PK": f"TENANT#{tenant_id}#INTEGRATION#{integration_id}", "SK": "METADATA"}


class RefreshLock:
    def __init__(
        self,
        table: Any,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._table = table
        self._clock = clock
        self._sleep = sleep

    def acquire(
        self,
        tenant_id: str,
        integration_id: str,
        *,
        wait_seconds: float = 0,
        poll_seconds: float = 0.5,
    ) -> str | None:
        """Take the lock; returns the owner token, or ``None`` when it stayed held.

        Waits up to ``wait_seconds`` (the holder's TTL bounds how long that can be).
        """
        owner = uuid.uuid4().hex
        deadline = self._clock() + wait_seconds
        while True:
            now = int(self._clock())
            try:
                self._table.update_item(
                    Key=_key(tenant_id, integration_id),
                    UpdateExpression="SET #until = :expiry, #owner = :owner",
                    # The record must exist: the lock never creates one.
                    ConditionExpression=(
                        "attribute_exists(PK) AND (attribute_not_exists(#until) OR #until < :now)"
                    ),
                    ExpressionAttributeNames={"#until": _UNTIL, "#owner": _OWNER},
                    ExpressionAttributeValues={
                        ":expiry": now + LOCK_TTL_SECONDS,
                        ":owner": owner,
                        ":now": now,
                    },
                )
                return owner
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
            if self._clock() >= deadline:
                logger.info(
                    "Refresh lock already held",
                    extra={"tenant_id": tenant_id, "integration_id": integration_id},
                )
                return None
            self._sleep(poll_seconds)

    def release(self, tenant_id: str, integration_id: str, owner: str) -> None:
        """Free the lock if this owner still holds it; never raises."""
        try:
            self._table.update_item(
                Key=_key(tenant_id, integration_id),
                UpdateExpression="REMOVE #until, #owner",
                ConditionExpression="#owner = :owner",
                ExpressionAttributeNames={"#until": _UNTIL, "#owner": _OWNER},
                ExpressionAttributeValues={":owner": owner},
            )
        except ClientError as exc:
            # Lost to the TTL and taken by another holder: theirs to release.
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                logger.exception(
                    "Failed to release refresh lock",
                    extra={"tenant_id": tenant_id, "integration_id": integration_id},
                )
        except Exception:  # noqa: BLE001 - the TTL frees it anyway
            logger.exception(
                "Failed to release refresh lock",
                extra={"tenant_id": tenant_id, "integration_id": integration_id},
            )
