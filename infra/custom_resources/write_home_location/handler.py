"""CloudFormation Custom Resource: the ``LOCATION#home`` record.

``ModelRuntimeStack`` owns the home location's facts — partition, account, region, the
isolated model network, the artifact bucket, image repository and KMS key, the drivers
this environment may list and the residency tags — and this handler writes them into the
``models-runtime`` table in the schema task 1.0c defined
(``backend/src/models/runtime/state/entities.py::Location``), so ``GET
/models/runtime/locations`` reads exactly what the stack declared.

Idempotent by construction:

* **Create / Update** — one consistent ``GetItem`` of ``PK = LOCATION#home, SK =
  LOCATION``. Absent: a conditional ``PutItem`` at ``record_version = 1``. Present: only the
  stack-owned fields that differ are ``SET``, ``record_version`` is bumped by one, and the
  write is conditional on the version just read, so a concurrent writer (a status
  change) is never silently overwritten. Nothing differs: no write at all, so a re-run
  never bumps the version a preview or plan bound. ``status`` and ``health``
  belong to the location rules and the health probe, not to CDK, and are set only on
  create.
* **Delete** — removes the record. The stack is being destroyed, and teardown tears the
  runtime down before it.

Every AWS failure raises: the Provider framework reports FAILED only for an exception
(``infra/tests/custom_resources/test_provider_handlers_raise_on_failure.py``).

Stdlib + boto3 only. Properties (CloudFormation sends every value as a string or list):
``TableName``, ``Partition``, ``AccountId``, ``Region``, ``NetworkProfile``
(``{subnetIds, securityGroupId, routeTableIds}``), ``ArtifactBucket``,
``ImageRepository``, ``KmsKeyArn``, ``EnabledDrivers`` (driver ids),
``DriverVersionRange``, ``ResidencyJurisdictions``, ``ResidencyTags``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

#: Keys and constants of the ``Location`` item (backend ``runtime_table.py``).
PK = "LOCATION#home"
SK = "LOCATION"
LOCATION_ID = "home"
ITEM_KIND = "location"
INITIAL_STATUS = "enabled"
#: The API's ``networkProfile`` label: CoreStack creates home's VPC pieces.
NETWORK_PROFILE_LABEL = "managed"
WRITER = "system.modelctl-home-location"

#: Attributes this resource owns; an Update compares and rewrites only these.
MANAGED_FIELDS = (
    "kind",
    "partition",
    "account_id",
    "region",
    "drivers",
    "residency",
    "network_profile",
    "network",
    "artifact_stores",
)

_SER = TypeSerializer()
_DESER = TypeDeserializer()

dynamodb = boto3.client("dynamodb")


def _now() -> str:
    """The runtime table's fixed-width UTC instant (``clock.format_instant``)."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _strings(value: Any) -> list[str]:
    """A CloudFormation list property (a list, a comma-separated string, or absent)."""
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    return [str(v) for v in value if str(v)]


def _required(props: dict[str, Any], name: str) -> str:
    value = props.get(name)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} is required")
    return value


def desired_fields(props: dict[str, Any]) -> dict[str, Any]:
    """The stack-owned attributes of the home location, in storage (snake_case) form."""
    network = props.get("NetworkProfile") or {}
    if not isinstance(network, dict):
        raise ValueError("NetworkProfile must be an object")
    subnet_ids = _strings(network.get("subnetIds"))
    security_group_id = network.get("securityGroupId") or ""
    route_table_ids = _strings(network.get("routeTableIds"))
    if not subnet_ids or not security_group_id or not route_table_ids:
        raise ValueError("NetworkProfile needs subnetIds, securityGroupId and routeTableIds")
    version_range = _required(props, "DriverVersionRange")
    return {
        "kind": "home",
        "partition": _required(props, "Partition"),
        "account_id": _required(props, "AccountId"),
        "region": _required(props, "Region"),
        "drivers": [
            {"id": driver_id, "version_range": version_range, "capabilities": {}}
            for driver_id in _strings(props.get("EnabledDrivers"))
        ],
        "residency": {
            "jurisdictions": _strings(props.get("ResidencyJurisdictions")),
            "tags": _strings(props.get("ResidencyTags")),
        },
        "network_profile": NETWORK_PROFILE_LABEL,
        # Not part of the API response (LocationResponse copies fields one by one), and
        # ignored on hydrate by the InternalModel ``extra="ignore"`` contract.
        "network": {
            "subnet_ids": subnet_ids,
            "security_group_id": security_group_id,
            "route_table_ids": route_table_ids,
        },
        "artifact_stores": {
            "bucket": _required(props, "ArtifactBucket"),
            "repository": _required(props, "ImageRepository"),
            "kms_key_arn": _required(props, "KmsKeyArn"),
        },
    }


def _key() -> dict[str, Any]:
    return {"PK": {"S": PK}, "SK": {"S": SK}}


def _get(table: str) -> dict[str, Any] | None:
    response = dynamodb.get_item(TableName=table, Key=_key(), ConsistentRead=True)
    raw = response.get("Item")
    if not raw:
        return None
    return {k: _DESER.deserialize(v) for k, v in raw.items()}


def _plain(value: Any) -> Any:
    """Deserialized DynamoDB values (``Decimal``) in the shape ``desired_fields`` uses."""
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, Decimal):
        return int(value) if value == int(value) else float(value)
    return value


def _create(table: str, fields: dict[str, Any]) -> int:
    now = _now()
    item = {
        "PK": PK,
        "SK": SK,
        "item_kind": ITEM_KIND,
        "location_id": LOCATION_ID,
        "status": INITIAL_STATUS,
        "status_key": f"{ITEM_KIND}#{INITIAL_STATUS}",
        "cost_tier": "standard",
        "record_version": 1,
        "installed_by": WRITER,
        "installed_at": now,
        "updated_at": now,
        **fields,
    }
    dynamodb.put_item(
        TableName=table,
        Item={k: _SER.serialize(v) for k, v in item.items()},
        ConditionExpression="attribute_not_exists(PK)",
    )
    return 1


def _update(table: str, current: dict[str, Any], fields: dict[str, Any]) -> int:
    changed = {k: v for k, v in fields.items() if _plain(current.get(k)) != v}
    version = int(_plain(current.get("record_version", 1)))
    if not changed:
        return version
    names = {f"#f{i}": k for i, k in enumerate(changed)}
    values = {f":v{i}": _SER.serialize(v) for i, v in enumerate(changed.values())}
    sets = [f"#f{i} = :v{i}" for i in range(len(changed))]
    names["#rv"] = "record_version"
    names["#ua"] = "updated_at"
    values[":expected"] = _SER.serialize(version)
    values[":next"] = _SER.serialize(version + 1)
    values[":now"] = _SER.serialize(_now())
    dynamodb.update_item(
        TableName=table,
        Key=_key(),
        UpdateExpression="SET " + ", ".join([*sets, "#rv = :next", "#ua = :now"]),
        ConditionExpression="#rv = :expected",
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )
    logger.info("Updated home location fields %s", sorted(changed))
    return version + 1


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:  # noqa: ARG001
    """Lambda entry point — called by the CDK Provider framework."""
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})
    table = _required(props, "TableName")
    physical_id = f"models-runtime-home-location-{table}"

    if request_type == "Delete":
        try:
            dynamodb.delete_item(TableName=table, Key=_key())
        except dynamodb.exceptions.ResourceNotFoundException:
            # Only a missing TABLE is tolerated (a create that failed before the table
            # existed, rolled back): there is no record to remove. Every other failure,
            # including AccessDenied, still raises.
            logger.info("Table %s does not exist; no home location to delete", table)
            return {"PhysicalResourceId": physical_id}
        logger.info("Deleted the home location record from %s", table)
        return {"PhysicalResourceId": physical_id}

    fields = desired_fields(props)
    current = _get(table)
    version = _create(table, fields) if current is None else _update(table, current, fields)
    logger.info("Home location in %s is at record_version %s", table, version)
    return {"PhysicalResourceId": physical_id, "Data": {"RecordVersion": str(version)}}
