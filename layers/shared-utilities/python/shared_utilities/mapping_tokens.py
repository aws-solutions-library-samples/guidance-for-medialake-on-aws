"""The per-domain ``PUT _mapping`` token bucket, in the owner's own table.

The bucket allows 2 concurrent ``PUT _mapping`` calls per domain. It lives in the
owner's table and bounds mapping fan-out across all tenants.

**What it bounds.** One SYSTEM publish fans out to one reconcile run per tenant.
Each run may ``PUT _mapping`` several namespaces. The FIFO group serialises runs for one
(family, tenant) but not across tenants, so on a deploy with a hundred tenants the only
thing between the cluster and a hundred concurrent mapping updates is this bucket.
``index.mapping.total_fields.limit`` is checked per request, and cluster-state publishing
is serial, so an unbounded burst turns into a queue inside the cluster manager rather than
into refusals — which is exactly the failure that looks like "OpenSearch is slow".

**How.** One item per slot, leased with a conditional write. A lease carries an expiry, so
a Lambda killed mid-``PUT`` frees its slot by itself: nothing holds a token across an
invocation, and no sweeper is needed. A caller that cannot get a slot waits and retries;
if it still cannot, it raises :class:`MappingTokensBusyError` and the FIFO message is retried,
which costs a redelivery and never a dropped mapping.

The bucket is deliberately NOT a counter on one item: a counter needs a decrement on every
exit path to stay correct, and a killed invocation skips every exit path.
"""

from __future__ import annotations

import os
import random
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.content_mapping import Family
from shared_utilities.exceptions import MediaLakeError

__all__ = [
    "MAPPING_TOKENS_PER_DOMAIN",
    "TOKEN_LEASE_SECONDS",
    "MappingTokenBucket",
    "MappingTokensBusyError",
    "token_partition",
]

logger = Logger(child=True)

#: Concurrent ``PUT _mapping`` calls one domain may have in flight.
MAPPING_TOKENS_PER_DOMAIN = 2

#: How long one token is held before it expires on its own. Comfortably longer than a
#: ``PUT _mapping`` plus its read-back, and far shorter than a Lambda timeout, so a killed
#: invocation's slot comes back within one sweep rather than at the next deploy.
TOKEN_LEASE_SECONDS = 60

#: The waits between attempts to take a slot, in seconds. Jittered, because every tenant's
#: run of one SYSTEM publish starts at the same moment and un-jittered retries would keep
#: colliding in step.
_RETRY_DELAYS_S: tuple[float, ...] = (0.2, 0.5, 1.0, 2.0, 4.0)

_HOLDER = "heldBy"
_EXPIRES = "expiresAt"


class MappingTokensBusyError(MediaLakeError):
    """No mapping slot was free within the retry window; the run is retried."""

    def __init__(self, message: str) -> None:
        super().__init__(message, error_code="MAPPING_TOKENS_BUSY", status_code=503)
        self.retryable = True


def token_partition(family: Family | str) -> str:
    """``MAPPINGTOKEN#{family}``: the partition holding one family's slots.

    Its own partition, not the ``CONTENTINDEX#{family}`` one, so the sweep's Query over a
    family's tenants never pages over the slots, and a slot can never be read as a row.
    """
    return f"MAPPINGTOKEN#{Family(family).value}"


class MappingTokenBucket:
    """``tokens`` leases over one family's slots in the owner's table.

    Args:
        table_name: The owner's table.
        family: The family whose bucket this is.
        tokens: How many slots exist.
        lease_seconds: How long one lease lasts.
        table: Injectable boto3 ``Table`` for tests.
        clock: Injectable epoch-seconds clock.
        sleep: Injectable sleep, so a test does not wait.
    """

    def __init__(
        self,
        table_name: str,
        family: Family | str,
        *,
        tokens: int = MAPPING_TOKENS_PER_DOMAIN,
        lease_seconds: int = TOKEN_LEASE_SECONDS,
        table: Any | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        delays_s: tuple[float, ...] = _RETRY_DELAYS_S,
    ) -> None:
        if tokens < 1:
            raise MappingTokensBusyError("A mapping bucket with no slots would refuse every run.")
        self._table_name = table_name
        self._family = Family(family)
        self._tokens = tokens
        self._lease = lease_seconds
        self._table = table
        self._clock = clock
        self._sleep = sleep
        self._delays = delays_s

    def _resource(self) -> Any:
        if self._table is None:
            region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
            self._table = boto3.resource("dynamodb", region_name=region).Table(self._table_name)
        return self._table

    def _try_slot(self, slot: int, holder: str) -> bool:
        """Take one slot if it is free or its lease has expired."""
        now = int(self._clock())
        try:
            self._resource().put_item(
                Item={
                    "PK": token_partition(self._family),
                    "SK": f"SLOT#{slot:02d}",
                    "entity_type": "mapping_token",
                    _HOLDER: holder,
                    _EXPIRES: now + self._lease,
                },
                ConditionExpression=(
                    "attribute_not_exists(#holder) OR #expires < :now OR #holder = :holder"
                ),
                ExpressionAttributeNames={"#holder": _HOLDER, "#expires": _EXPIRES},
                ExpressionAttributeValues={":now": now, ":holder": holder},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def _release(self, slot: int, holder: str) -> None:
        """Free a slot, but only if we still hold it.

        Conditional on the holder: an expired lease may already have been taken by another
        run, and clearing it then would let a third run in while the second still holds it.
        A failed release is logged and left to expire — it costs one lease, never a lost
        mapping.
        """
        try:
            self._resource().delete_item(
                Key={"PK": token_partition(self._family), "SK": f"SLOT#{slot:02d}"},
                ConditionExpression="#holder = :holder",
                ExpressionAttributeNames={"#holder": _HOLDER},
                ExpressionAttributeValues={":holder": holder},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            logger.warning(
                "A mapping token had already been taken over; leaving it to expire",
                extra={"family": self._family.value, "slot": slot},
            )

    @contextmanager
    def hold(self) -> Iterator[int]:
        """Hold one slot for the body, then release it; yields the slot number.

        Raises:
            MappingTokensBusyError: every slot was held through the whole retry window.
        """
        holder = uuid.uuid4().hex
        order = list(range(self._tokens))
        random.shuffle(order)
        for attempt, delay in enumerate((0.0, *self._delays)):
            if delay:
                self._sleep(delay * (0.5 + random.random()))
            for slot in order:
                if not self._try_slot(slot, holder):
                    continue
                try:
                    yield slot
                finally:
                    self._release(slot, holder)
                return
            logger.debug(
                "Every mapping token is held; waiting",
                extra={"family": self._family.value, "attempt": attempt},
            )
        raise MappingTokensBusyError(
            f"All {self._tokens} {self._family.value} mapping tokens were held; the run is retried."
        )
