"""Which of the assets the mirror found in Derived still exist — for the knowledge-base mirror.

The mirror copies proxies out of Derived, and Derived keeps a permanently deleted asset's
objects (no worker removes them, and the bucket policy denies deletes to everything but
platform roles). Without a liveness check every purged asset was re-copied and re-embedded
on every sync: 76 objects for 38 purged programmes on a test deployment.

Asked of exactly the assets the mirror is about to copy, not of the tenant: a `BatchGetItem`
on each candidate's `META#CORE` row, keyed by tenant AND asset. There is no tenant-level
index on the assets table, and the alternative — a scan filtered to one tenant — reads the
whole multi-tenant table on every sync (and is refused by the unscoped-scan guardrail for
exactly that reason). The candidate set is bounded by the Derived listing the sync already
performs, so this read scales with work the sync is doing anyway.

Read from the ASSETS table, the source of truth, rather than the search index: this worker
runs outside the VPC and the OpenSearch domain is VPC-only.

Import-root rule: loaded with the worker directory as the import root, so no relative
imports (see the repo's Lambda import idiom).
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterable
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import BotoCoreError, ClientError

logger = Logger(child=True)

#: Lifecycle states the query path already treats as gone.
_GONE = {"deleted", "archived", "trashed", "purging"}
#: DynamoDB's BatchGetItem ceiling.
_BATCH = 100
#: Rounds of UnprocessedKeys retry before giving up and answering "unknown".
_MAX_ROUNDS = 5


def _core_key(tenant_id: str, asset_id: str) -> dict[str, str]:
    return {"PK": f"TENANT#{tenant_id}#ASSET#{asset_id}", "SK": "META#CORE"}


def live_among(
    tenant_id: str,
    asset_ids: Iterable[str],
    *,
    dynamodb: Any | None = None,
) -> set[str] | None:
    """The subset of ``asset_ids`` this tenant holds as live, or ``None`` if unknowable.

    ``None`` — not an empty set — for every failure. The mirror then keeps its old
    behaviour of trusting the key layout; an empty set would read as "every asset is gone"
    and delete the tenant's whole knowledge-base corpus on a transient error.
    """
    table = os.environ.get("ASSETS_TABLE_NAME", "")
    if not table:
        logger.warning("ASSETS_TABLE_NAME not set; mirroring by key layout alone")
        return None
    ids = sorted(set(asset_ids))
    if not ids:
        return set()
    try:
        client = dynamodb or boto3.resource("dynamodb")
        live: set[str] = set()
        for start in range(0, len(ids), _BATCH):
            request: dict[str, Any] = {
                table: {
                    "Keys": [_core_key(tenant_id, a) for a in ids[start : start + _BATCH]],
                    "ProjectionExpression": "asset_id, #s",
                    "ExpressionAttributeNames": {"#s": "status"},
                }
            }
            for attempt in range(_MAX_ROUNDS):
                page = client.batch_get_item(RequestItems=request)
                for item in page.get("Responses", {}).get(table, []):
                    if str(item.get("status") or "") in _GONE:
                        continue
                    if item.get("asset_id"):
                        live.add(str(item["asset_id"]))
                request = page.get("UnprocessedKeys") or {}
                if not request:
                    break
                time.sleep(min(0.05 * 2**attempt, 1.0))
            else:
                logger.warning(
                    "Liveness read left keys unprocessed; mirroring by key layout alone",
                    extra={"tenant_id": tenant_id},
                )
                return None
        return live
    except (ClientError, BotoCoreError) as exc:
        logger.warning(
            "Could not read asset liveness; mirroring by key layout alone",
            extra={"tenant_id": tenant_id, "error": str(exc)[:300]},
        )
        return None
