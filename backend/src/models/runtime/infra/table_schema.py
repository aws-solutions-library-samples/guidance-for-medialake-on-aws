"""The ``models-runtime`` table definition: one source for CDK and tests.

Stdlib only — no boto3, no CDK, no package-relative imports — so the
``ModelRuntimeStack`` can load this file directly and build its ``TableV2`` from
:data:`TABLE_DEFINITION`, and the moto tests create the table from the same dict with
:func:`create_table_kwargs`. Neither can drift from the other.

Storage attribute names are snake_case (AGENTS.md backend rule 12); the design's
camelCase names (``itemKind``, ``deadlineAt``, ``attachedSatelliteRef``) are the API
spelling of the same fields.
"""

from __future__ import annotations

import copy
from typing import Any

__all__ = [
    "ATTACHMENT_INDEX",
    "ENDPOINT_INDEX",
    "INDEX_PROJECTIONS",
    "LOCATION_INDEX",
    "MAX_INCLUDE_ATTRIBUTES",
    "RECONCILE_FIELDS",
    "STATUS_INDEX",
    "TABLE_BASE_NAME",
    "TABLE_DEFINITION",
    "TTL_ATTRIBUTE",
    "create_table_kwargs",
]

#: The logical table name; CDK prefixes it ``{prefix}-{env}-``.
TABLE_BASE_NAME = "models-runtime"
TTL_ATTRIBUTE = "ttl"

STATUS_INDEX = "status-index"
ENDPOINT_INDEX = "endpoint-index"
LOCATION_INDEX = "location-index"
ATTACHMENT_INDEX = "satellite-attachment-index"

#: What the reconcile job, the endpoint-event mapper and the location matrix read
#: from an index row without a second ``GetItem``: identity, status, deadline inputs,
#: driver and the names the driver ``observe``/``probe`` needs.
RECONCILE_FIELDS: tuple[str, ...] = (
    "item_kind",
    "status",
    "status_reason",
    "error_code",
    "installation_id",
    "deployment_id",
    "rollout_id",
    "plan_id",
    "version",
    "profile",
    "location_id",
    "driver_id",
    "driver_version",
    "image_key",
    "current_version",
    "desired_version",
    "physical_names",
    "registry_refs",
    "operation",
    "current_wave",
    "deadline_at",
    "updated_at",
)

_LOCATION_FIELDS: tuple[str, ...] = (
    "location_id",
    "kind",
    "status",
    "satellite_attachment",
    "satellite_ref",
    "record_version",
)

_INDEX_KEYS: dict[str, tuple[tuple[str, str], ...]] = {
    STATUS_INDEX: (("status_key", "HASH"), ("deadline_at", "RANGE")),
    ENDPOINT_INDEX: (("endpoint_name", "HASH"),),
    LOCATION_INDEX: (("location_id", "HASH"), ("item_kind", "RANGE")),
    ATTACHMENT_INDEX: (("attached_satellite_ref", "HASH"),),
}

#: Non-key attributes each index projects (index keys and table keys are always there).
INDEX_PROJECTIONS: dict[str, tuple[str, ...]] = {
    name: tuple(
        f
        for f in (_LOCATION_FIELDS if name == ATTACHMENT_INDEX else RECONCILE_FIELDS)
        if f not in {k for k, _ in keys} | {"PK", "SK"}
    )
    for name, keys in _INDEX_KEYS.items()
}

_KEY_ATTRS = sorted({"PK", "SK"} | {k for keys in _INDEX_KEYS.values() for k, _ in keys})

#: DynamoDB allows at most 20 non-key attributes in one index's INCLUDE projection (and
#: 100 across all of a table's indexes). An index that needs more projects ALL attributes
#: instead; INDEX_PROJECTIONS still names what its readers rely on.
MAX_INCLUDE_ATTRIBUTES = 20


def _projection(name: str) -> dict[str, Any]:
    fields = INDEX_PROJECTIONS[name]
    if len(fields) > MAX_INCLUDE_ATTRIBUTES:
        return {"ProjectionType": "ALL"}
    return {"ProjectionType": "INCLUDE", "NonKeyAttributes": list(fields)}


TABLE_DEFINITION: dict[str, Any] = {
    "KeySchema": [
        {"AttributeName": "PK", "KeyType": "HASH"},
        {"AttributeName": "SK", "KeyType": "RANGE"},
    ],
    "AttributeDefinitions": [{"AttributeName": a, "AttributeType": "S"} for a in _KEY_ATTRS],
    "GlobalSecondaryIndexes": [
        {
            "IndexName": name,
            "KeySchema": [{"AttributeName": a, "KeyType": t} for a, t in keys],
            "Projection": _projection(name),
        }
        for name, keys in _INDEX_KEYS.items()
    ],
    "BillingMode": "PAY_PER_REQUEST",
    "TimeToLiveSpecification": {"AttributeName": TTL_ATTRIBUTE, "Enabled": True},
}


def create_table_kwargs(table_name: str) -> dict[str, Any]:
    """``CreateTable`` arguments (TTL is a separate ``UpdateTimeToLive`` call)."""
    kwargs = copy.deepcopy(TABLE_DEFINITION)
    kwargs.pop("TimeToLiveSpecification")
    kwargs["TableName"] = table_name
    return kwargs
