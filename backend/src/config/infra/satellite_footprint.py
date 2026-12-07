"""Which satellites share one account and region's regional foundation.

A same-account or cross-account satellite's foundation (buckets, event bus, forwarding rule,
DLQ, redrive Lambda, layers) is named by account and region only, never by tenant. Two
satellites can therefore share one foundation: a tenant's region for its pipelines and the
``PLATFORM`` satellite AI Models locations attach to, in the same account and region.

Decommissioning deletes that foundation, so it must first know whether another live satellite
still uses it. Satellites live under each owner's ``TENANT#<id>`` partition and there is no
index by account and region, so this reads across partitions on purpose: it is a platform-level
infrastructure question, and it returns only satellite ids and owners, never tenant data.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr

#: Statuses whose satellite no longer holds the foundation.
_RELEASED = ("decommissioned", "failed")


def other_live_satellites(
    region: str, account_id: str, satellite_id: str, table_name: str | None = None
) -> list[dict[str, Any]]:
    """``[{satellite_id, tenant_id, status}]`` of every other satellite on this footprint."""
    table = boto3.resource("dynamodb").Table(table_name or os.environ.get("CONFIG_TABLE_NAME", ""))
    sk = f"SATELLITE#region#{region}#account#{account_id}"
    kwargs: dict[str, Any] = {
        "FilterExpression": Attr("SK").eq(sk)
        & Attr("entity_type").eq("SATELLITE")
        & ~Attr("satellite_id").eq(satellite_id)
        & ~Attr("status").is_in(list(_RELEASED)),
        "ProjectionExpression": "satellite_id, tenant_id, #s",
        "ExpressionAttributeNames": {"#s": "status"},
    }
    out: list[dict[str, Any]] = []
    while True:
        page = table.scan(**kwargs)
        out.extend(
            {
                "satellite_id": i.get("satellite_id"),
                "tenant_id": i.get("tenant_id"),
                "status": i.get("status"),
            }
            for i in page.get("Items", [])
        )
        if not page.get("LastEvaluatedKey"):
            return out
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
