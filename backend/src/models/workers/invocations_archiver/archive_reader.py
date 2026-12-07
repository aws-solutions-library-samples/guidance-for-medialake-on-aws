"""Archive reader — serves ``tier=archive`` invocation queries from the Iceberg export.

Thin, like the archiver beside it: the mechanism lives in
``shared_utilities.invocation_cold`` and this module supplies only what is Models
knowledge — which table to read and that its scope column is a MODEL.

WHY THIS IS A LAMBDA THE API INVOKES, NOT CODE IN THE API
--------------------------------------------------------
The Models API is TypeScript; the validated path from a value to cold-tier SQL is
Python. ``shared_utilities.cold_store`` owns the identifier rule, the type allowlist
and ``sql_string_literal`` — including its measured proof that an Athena ``?`` is NOT
a bound value but substituted text evaluated as an expression. Reimplementing that in
TypeScript would be a second copy of the reasoning that protects the history read, and
the second copy is the one that gets it wrong.

So the API invokes this function directly, the same shape as the ONNX
``internal-lambda`` transport: one narrow ``lambda:InvokeFunction`` grant on one ARN,
no HTTP hop, no second auth scheme.

WHY THE TENANT IS TAKEN FROM THE REQUEST AND STILL TRUSTED
----------------------------------------------------------
The caller is the Models API running as its own role, and it has already
authenticated and authorised the request. This function is not reachable by anything
else — its resource policy admits only that role — so the tenant it passes is an
authorisation decision already made, not user input. It is still applied as a
mandatory filter on every query, so a bug that omitted it produces no rows rather
than another tenant's.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from invocations_archiver.cold_mappings import (
    INVOCATIONS_COLUMN_TYPES,
    INVOCATIONS_KEY_COLUMNS,
    INVOCATIONS_TABLE,
)
from invocations_archiver.handler import PROJECTION

from shared_utilities import background_middleware
from shared_utilities.cold_store import AthenaIcebergColdStore, ColdStoreError
from shared_utilities.invocation_cold import (
    ARCHIVE_LIST_COLUMNS,
    DEFAULT_ARCHIVE_LIMIT,
    MAX_ARCHIVE_LIMIT,
    read_archive,
)

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_cold_store: AthenaIcebergColdStore | None = None

#: Re-exported so the read contract stays visible from this module, which is where
#: anyone debugging an archive query looks first.
_PROJECTION = ARCHIVE_LIST_COLUMNS
MAX_LIMIT = MAX_ARCHIVE_LIMIT
DEFAULT_LIMIT = DEFAULT_ARCHIVE_LIMIT

#: What this domain calls its scope. The cold column is always ``scope_id`` so the
#: cross-domain view stays readable; the API names it for what it scopes.
SCOPE_KEY = "modelId"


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


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Answer one archive query.

    Returns ``{"items": [...], "searchedTier": "archive"}`` so the caller can pass the
    tier straight through — the API's contract is that every response says which tier
    answered, and deriving it in two places invites them to disagree.
    """
    try:
        result = read_archive(
            event,
            cold_store=cold_store(),
            projection=PROJECTION,
            scope_key=SCOPE_KEY,
            granularity=os.environ.get("COLD_PARTITION_GRANULARITY", "day"),
            on_json_error=lambda raw: logger.warning(
                "Unparseable JSON column in cold row", extra={"raw": raw}
            ),
        )
    except ColdStoreError:
        # Surfaced rather than turned into an empty page: the caller uses "no rows"
        # to mean "nothing was ever recorded", so a failed query reported as empty
        # would be a wrong answer rather than a missing one.
        logger.exception("Cold-tier archive read failed")
        raise

    logger.info(
        "Archive read complete",
        extra={"rows": len(result["items"]), "tenant_id": event.get("tenantId")},
    )
    return result
