"""Invocations retention — expires cold partitions older than the configured window.

WHY THIS EXISTS RATHER THAN S3 TABLES RECORD EXPIRATION
------------------------------------------------------
S3 Tables has a native row-TTL feature, and it looked like exactly the right tool.
It is not available to us: verified against ``<dev-account>``, the API answers
``MethodNotAllowedException`` on both PUT and GET for a customer-created table — an
existing one and a brand-new one alike — and the documentation confirms it is
limited to specific AWS-managed tables (S3 Storage Lens, SageMaker Catalog) plus S3
Metadata journal tables: *"record expiration options aren't available for S3 tables
that you create."*

So retention is ours to run.

WHY A PREDICATE RATHER THAN A PARTITION DROP
--------------------------------------------
Athena has no partition-level DDL for Iceberg. But the comparison is against the
PARTITION column, not the full timestamp, so Iceberg still prunes to whole
partitions and the delete is metadata work rather than a row-by-row rewrite. That is
the whole reason ``started_date`` is a real stored column.

WHY NOT ICEBERG TABLE PROPERTIES
--------------------------------
Expressing retention as ``history.expire.*`` table properties would look tidier and
would silently break maintenance: S3 Tables fails snapshot management for the ENTIRE
table if either of those properties is set, or if any user tag or branch exists. The
space this delete frees is reclaimed by snapshot expiry and unreferenced-file
removal, so disabling them to express retention would defeat the purpose.

DISABLED BY DEFAULT
-------------------
``COLD_RETENTION_DAYS`` of ``0`` means never expire, matching the platform default
(``cold_days``). Cost and invocation history is an audit trail, and a retention job
that silently started deleting it because nobody set a value would be the wrong
default to inherit.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from invocations_archiver.cold_mappings import (
    INVOCATIONS_COLUMN_TYPES,
    INVOCATIONS_KEY_COLUMNS,
    INVOCATIONS_RETENTION_COLUMN,
    INVOCATIONS_TABLE,
    invocation_partition,
)

from shared_utilities import background_middleware
from shared_utilities.cold_store import AthenaIcebergColdStore

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_cold_store: AthenaIcebergColdStore | None = None


def cold_store() -> AthenaIcebergColdStore:
    global _cold_store
    if _cold_store is None:
        _cold_store = AthenaIcebergColdStore(
            database=os.environ["COLD_NAMESPACE"],
            table=os.environ.get("COLD_TABLE", INVOCATIONS_TABLE),
            workgroup=os.environ["COLD_WORKGROUP"],
            column_types=INVOCATIONS_COLUMN_TYPES,
            key_columns=INVOCATIONS_KEY_COLUMNS,
            catalog=os.environ["COLD_CATALOG"],
        )
    return _cold_store


def retention_bound(*, days: int, granularity: str, now: datetime | None = None) -> str:
    """The partition value everything strictly below which is expired.

    Computed at the configured granularity so the comparison is against values of
    the same shape as the stored column — a ``day``-granularity table compared
    against an hour-precision bound would expire a partial partition on a string
    comparison, which is not what "older than N days" means.
    """
    moment = (now or datetime.now(UTC)) - timedelta(days=days)
    return invocation_partition(moment.isoformat(timespec="milliseconds"), granularity=granularity)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Expire cold partitions older than ``COLD_RETENTION_DAYS``."""
    days = int(os.environ.get("COLD_RETENTION_DAYS", "0"))
    if days <= 0:
        logger.info("Cold retention disabled (COLD_RETENTION_DAYS=0); nothing to expire")
        return {"expired": False, "reason": "disabled"}

    granularity = os.environ.get("COLD_PARTITION_GRANULARITY", "day")
    bound = retention_bound(days=days, granularity=granularity)

    logger.info(
        "Expiring cold invocations",
        extra={"before": bound, "days": days, "granularity": granularity},
    )
    cold_store().delete_before(column=INVOCATIONS_RETENTION_COLUMN, value=bound)
    # Deliberately no row count: Athena reports one for a DELETE, but reading it
    # would mean a second API call per run for a number nothing acts on, and an
    # absent count must not read as "deleted nothing".
    logger.info("Expired cold invocations", extra={"before": bound})
    return {"expired": True, "before": bound}
