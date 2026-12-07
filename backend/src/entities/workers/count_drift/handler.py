"""Daily sampled count-drift check.

Entity link counts are not stored anywhere: the API reads them from the relationship
and asset-link OpenSearch indexes. Those indexes are projections, so they can fall
behind or lose a document. This check takes a bounded random sample of entities per
tenant, counts each sampled entity's links from the authoritative ``REL#`` rows with
a strongly consistent query, compares them with what the indexes report, and
publishes the number of entities that disagree as ``CountDrift``. An alarm fires on
any non-zero value. The existing rebuild path is the recovery.

A mismatch seen on the first pass is looked at again after a short wait, because a
link written seconds ago is legitimately ahead of its projection. Only entities that
still disagree count as drift.

Counting rules mirror ``search_gateway.link_totals_many``:

* a link to another entity counts once at each end, and a self-link counts twice
  (it matches both the source and the target term);
* a link whose other endpoint is an asset is an asset link and counts toward the
  asset total only.

Logs carry tenant ids, entity ids and counts. Nothing from the entity itself.
"""

from __future__ import annotations

import math
import os
import random
import time
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from boto3.dynamodb.conditions import Key
from infra import search_gateway
from infra.identity_repository import IdentityRepository
from infra.repositories import EntityRepository, _table

from shared_utilities import background_middleware
from shared_utilities import entity_keys as ek

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: Entities sampled per tenant per run (deploy-configured through the environment).
SAMPLE_PER_TENANT = int(os.environ.get("COUNT_DRIFT_SAMPLE_PER_TENANT", "50"))
#: Seconds to wait before re-checking a mismatch, so in-flight projections settle.
RECHECK_DELAY_SECONDS = float(os.environ.get("COUNT_DRIFT_RECHECK_DELAY_SECONDS", "30"))
#: Mismatched entity ids written to the log per tenant, to keep a bad run readable.
MAX_LOGGED_IDS = 20

_ASSET = "asset"

#: ``(relationship_count, asset_count)`` per entity id, as the indexes report them.
TotalsFn = Callable[[str, list[str]], dict[str, tuple[int, int]]]

_repository = EntityRepository()
_identity = IdentityRepository()


def authoritative_counts(rows: list[dict[str, Any]]) -> tuple[int, int]:
    """``(relationship_count, asset_count)`` from one entity's ``REL#`` rows."""
    relationships = assets = 0
    for row in rows:
        direction = row.get("direction")
        if direction == "self":
            relationships += 2
            continue
        other_type = row.get("target_type") if direction == "outgoing" else row.get("source_type")
        if other_type == _ASSET:
            assets += 1
        else:
            relationships += 1
    return relationships, assets


def sample_entity_ids(tenant_id: str, size: int, rng: random.Random) -> list[str]:
    """Up to *size* entity ids drawn from ``GSI_ENTITY_ENUM``.

    Shards are visited in random order and one bounded page is read from each until
    there are enough candidates; the sample is then drawn at random from them. The
    read is capped, so a very large tenant is sampled from the head of its shards
    rather than scanned.
    """
    if size <= 0:
        return []
    shards = list(range(ek.SHARDS))
    rng.shuffle(shards)
    per_shard = max(1, math.ceil(size * 2 / ek.SHARDS))
    prefix = ek.enum_keys("t", "e")["ENUM_SK"].removesuffix("e")
    pool: list[str] = []
    for shard in shards:
        response = _table().query(
            IndexName=ek.ENUM_INDEX,
            KeyConditionExpression=Key("ENUM_PK").eq(f"TENANT#{tenant_id}#SHARD#{shard:02d}"),
            Limit=per_shard,
        )
        pool.extend(str(i["ENUM_SK"]).removeprefix(prefix) for i in response.get("Items", []))
        if len(pool) >= size * 2:
            break
    return rng.sample(pool, min(size, len(pool)))


def _mismatches(
    tenant_id: str, entity_ids: list[str], totals: TotalsFn
) -> dict[str, dict[str, int]]:
    projected = totals(tenant_id, entity_ids)
    found: dict[str, dict[str, int]] = {}
    for entity_id in entity_ids:
        rows = _repository.list_relationships(tenant_id, entity_id)
        truth = authoritative_counts(rows)
        seen = projected.get(entity_id, (0, 0))
        if truth != seen:
            found[entity_id] = {
                "relationships": truth[0],
                "relationships_indexed": seen[0],
                "assets": truth[1],
                "assets_indexed": seen[1],
            }
    return found


def check_tenant(
    tenant_id: str,
    *,
    sample_size: int = SAMPLE_PER_TENANT,
    totals: TotalsFn = search_gateway.link_totals_many,
    rng: random.Random | None = None,
    recheck_delay: float = RECHECK_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Sample one tenant and return ``{"checked", "drift", "drifted": {id: counts}}``."""
    sampled = sample_entity_ids(tenant_id, sample_size, rng or random.Random())
    if not sampled:
        return {"checked": 0, "drift": 0, "drifted": {}}
    first = _mismatches(tenant_id, sampled, totals)
    drifted = first
    if first:
        sleep(recheck_delay)
        drifted = _mismatches(tenant_id, sorted(first), totals)
    return {"checked": len(sampled), "drift": len(drifted), "drifted": drifted}


def run(
    tenants: list[str] | None = None,
    *,
    sample_size: int = SAMPLE_PER_TENANT,
    totals: TotalsFn = search_gateway.link_totals_many,
    rng: random.Random | None = None,
    recheck_delay: float = RECHECK_DELAY_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, int]:
    """Check every active tenant. A tenant that cannot be checked fails the run."""
    tenant_ids = tenants if tenants is not None else _identity.list_active_tenants()
    checked = drift = 0
    for tenant_id in tenant_ids:
        result = check_tenant(
            tenant_id,
            sample_size=sample_size,
            totals=totals,
            rng=rng,
            recheck_delay=recheck_delay,
            sleep=sleep,
        )
        checked += result["checked"]
        drift += result["drift"]
        if result["drift"]:
            logger.warning(
                "Entity count drift",
                extra={
                    "tenant_id": tenant_id,
                    "checked": result["checked"],
                    "drift": result["drift"],
                    "entities": dict(list(result["drifted"].items())[:MAX_LOGGED_IDS]),
                },
            )
    summary = {"tenants": len(tenant_ids), "checked": checked, "drift": drift}
    metrics.add_metric(name="CountDrift", unit=MetricUnit.Count, value=drift)
    metrics.add_metric(name="CountDriftChecked", unit=MetricUnit.Count, value=checked)
    logger.info("Entity count drift check", extra=summary)
    return summary


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, int]:  # noqa: ARG001
    return run()
