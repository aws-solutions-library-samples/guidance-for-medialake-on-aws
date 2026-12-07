"""The satellite decommission guard for runtime-model locations (satellite side).

A satellite that hosts a runtime-model location must not be decommissioned: its foundation, agent
and buckets would be torn down under the models it serves, and the location's tombstone would
reference a satellite that no longer exists. A satellite is blocked while either holds:

* its record carries the ``model_runtime`` extension (the attach wrote it, and only the final
  location decommission clears it); or
* any ``LOCATION#`` item names it with an attachment that is not ``released``, whatever the
  location's status (``cleanup_pending`` and ``cleanup_abandoned`` keep blocking). The runtime
  table's sparse ``satellite-attachment-index`` holds exactly those items.

The check fails closed: if the runtime table cannot be read, the satellite is treated as blocked.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: The runtime table's name (``{prefix}-{env}-models-runtime``); unset where the runtime
#: control plane is not deployed, in which case only the extension is checked.
RUNTIME_TABLE_ENV = "MODELS_RUNTIME_TABLE_NAME"
ATTACHMENT_INDEX = "satellite-attachment-index"
MODEL_LOCATION_ATTACHED = "MODEL_LOCATION_ATTACHED"


class ModelLocationAttachedError(Exception):
    """The satellite hosts a runtime-model location; decommission is refused (409)."""

    code = MODEL_LOCATION_ATTACHED

    def __init__(self, locations: list[str]) -> None:
        self.locations = locations
        names = ", ".join(locations) if locations else "an unreadable runtime table"
        super().__init__(
            f"the satellite hosts runtime-model location(s) {names}; decommission the "
            "location first (Models → Locations), then the satellite"
        )


def model_location_blockers(
    satellite: Mapping[str, Any],
    *,
    table_name: str | None = None,
    client: Any = None,
) -> list[str]:
    """The location ids blocking ``satellite``'s decommission; empty when none does.

    ``satellite`` is the stored record (snake_case). Raises :class:`ModelLocationAttachedError`
    with no names when the runtime table cannot be read (fail closed).
    """
    blockers: list[str] = []
    extension = satellite.get("model_runtime")
    if extension:
        blockers.append(str((extension or {}).get("location_id") or "(unnamed location)"))
    table = table_name if table_name is not None else os.environ.get(RUNTIME_TABLE_ENV, "")
    if not table:
        return blockers
    ref = f"{satellite.get('tenant_id')}#{satellite.get('satellite_id')}"
    try:
        dynamodb = client or boto3.client("dynamodb")
        kwargs: dict[str, Any] = {
            "TableName": table,
            "IndexName": ATTACHMENT_INDEX,
            "KeyConditionExpression": "attached_satellite_ref = :ref",
            "ExpressionAttributeValues": {":ref": {"S": ref}},
            "ProjectionExpression": "location_id, satellite_attachment",
        }
        while True:
            page = dynamodb.query(**kwargs)
            for item in page.get("Items", []):
                if item.get("satellite_attachment", {}).get("S") == "released":
                    continue
                location = item.get("location_id", {}).get("S", "(unnamed location)")
                if location not in blockers:
                    blockers.append(location)
            if not page.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
    except Exception as exc:  # noqa: BLE001 - fail closed: unverifiable means blocked
        logger.exception(
            "runtime location check failed; refusing decommission",
            extra={"satellite_id": satellite.get("satellite_id")},
        )
        raise ModelLocationAttachedError(blockers) from exc
    return blockers


def assert_no_model_location(satellite: Mapping[str, Any], **kwargs: Any) -> None:
    """Raise :class:`ModelLocationAttachedError` when a runtime-model location blocks."""
    blockers = model_location_blockers(satellite, **kwargs)
    if blockers:
        raise ModelLocationAttachedError(blockers)
