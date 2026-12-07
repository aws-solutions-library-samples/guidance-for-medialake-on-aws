"""Whether the deployment enforces the signed service identity yet.

One auth-table record, written by the service-identity migration at the end of a
deploy (``infra/custom_resources/service_identity_migration``)::

    PK = "CONFIG#SERVICE_IDENTITY"   SK = "ENFORCEMENT"   {"mode": "enforcing"}

Until it says ``enforcing`` a proof-less service call takes the pre-proof header
path (see ``strategies/iam_strategy.py``). The window is the time between the
authorizer's own deploy and the end of the migration: callers whose code is pinned
at runtime (pipeline node and trigger Lambdas, connector Workers) cannot send the
proof until the migration has redeployed or upgraded them, and refusing them in
between would fail live pipelines and ingest mid-deploy.

One-way by construction: only the migration writes the record and it only ever
writes ``enforcing``. A read error counts as enforcing (fail closed).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

__all__ = ["ENFORCEMENT_KEY", "ENFORCING", "EnforcementMode", "MIGRATING"]

ENFORCEMENT_KEY = {"PK": "CONFIG#SERVICE_IDENTITY", "SK": "ENFORCEMENT"}
ENFORCING = "enforcing"
MIGRATING = "migrating"

#: How long a container trusts a "migrating" read. An "enforcing" read is final.
_MIGRATING_TTL_S = 30.0


class EnforcementMode:
    """Cached read of the enforcement record."""

    def __init__(self, table: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._table = table
        self._clock = clock
        self._lock = threading.Lock()
        self._enforcing = False
        self._checked_at: float | None = None

    def enforcing(self) -> bool:
        with self._lock:
            if self._enforcing:
                return True
            if self._checked_at is not None and self._clock() - self._checked_at < _MIGRATING_TTL_S:
                return False
        enforcing = self._read()
        with self._lock:
            self._enforcing = self._enforcing or enforcing
            self._checked_at = self._clock()
            return self._enforcing

    def _read(self) -> bool:
        if self._table is None:
            # No auth table: nothing can tell us we are migrating.
            return True
        try:
            item = self._table.get_item(Key=ENFORCEMENT_KEY).get("Item") or {}
        except Exception as exc:  # noqa: BLE001 — any failure to read fails closed
            logger.error(
                "service identity enforcement record unreadable — enforcing",
                extra={"error": str(exc)},
            )
            return True
        return str(item.get("mode", MIGRATING)) == ENFORCING
