"""Agents archive reader — serves archive invocation queries from the Iceberg export.

Thin by construction. The whole read — tenant scoping, partition pruning, the bounded
newest-first page, parsing Athena's all-text cells back into an item — lives in
``shared_utilities.invocation_cold``. This module supplies two facts: which table to
read, and that this domain's scope column is an AGENT.

WHY A SEPARATE LAMBDA RATHER THAN THE API DOING IT
--------------------------------------------------
Unlike Models, this domain's API is already Python, so the usual reason (the validated
path to cold-tier SQL is Python and the API is not) does not apply. It is still
separate for two others:

* An Athena query takes seconds and is billed by bytes scanned. Running it inside the
  API Lambda ties up a function sized and timed for interactive reads, and one slow
  archive query would sit in the same concurrency pool as every fast one.
* The API role would need ``athena:StartQueryExecution`` and Glue read on the cold
  namespace. Keeping that on a function that does nothing else means the interactive
  read path cannot query the lake at all, which is the blast radius worth having.

WHY THE TENANT IS TAKEN FROM THE REQUEST AND STILL TRUSTED
----------------------------------------------------------
The caller is the Agents API running as its own role, which has already authenticated
and authorised the request, and this function's resource policy admits only that role.
The tenant is therefore an authorisation decision already made rather than user input —
and it is still applied as a mandatory filter on every query, so a bug that dropped it
returns no rows rather than another tenant's.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.cold_mappings import (
    INVOCATIONS_COLUMN_TYPES,
    INVOCATIONS_KEY_COLUMNS,
    INVOCATIONS_TABLE,
)
from invocations_archiver.handler import PROJECTION

from shared_utilities import background_middleware
from shared_utilities.cold_store import AthenaIcebergColdStore, ColdStoreError
from shared_utilities.invocation_cold import read_archive

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_cold_store: AthenaIcebergColdStore | None = None

#: What this domain calls its scope. The cold column is always ``scope_id`` so the
#: cross-domain view stays readable with one template; each API names it for what it
#: actually scopes, which here is an agent.
SCOPE_KEY = "agentId"


def cold_store() -> AthenaIcebergColdStore:
    """Cached adapter — reused across warm invocations."""
    global _cold_store
    if _cold_store is None:
        _cold_store = AthenaIcebergColdStore(
            database=os.environ["COLD_NAMESPACE"],
            table=os.environ.get("COLD_TABLE", INVOCATIONS_TABLE),
            workgroup=os.environ["COLD_WORKGROUP"],
            column_types=INVOCATIONS_COLUMN_TYPES,
            key_columns=INVOCATIONS_KEY_COLUMNS,
            # S3 Tables is addressed as ``s3tablescatalog/{table_bucket}``; a bare
            # catalog name resolves to no bucket and every query fails with a
            # misleading "database not found".
            catalog=os.environ["COLD_CATALOG"],
        )
    return _cold_store


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Answer one archive query."""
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
        # Surfaced rather than turned into an empty page: the caller reads "no rows" as
        # "nothing was ever recorded", so a failed query reported as empty is a WRONG
        # answer rather than a missing one — and the tier signal would then claim the
        # archive had been searched when it had not.
        logger.exception("Cold-tier archive read failed")
        raise

    logger.info(
        "Archive read complete",
        extra={"rows": len(result["items"]), "tenant_id": event.get("tenantId")},
    )
    return result
