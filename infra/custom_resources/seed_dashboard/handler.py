"""CloudFormation Custom Resource handler for seeding dashboard definitions.

Seeds the platform default dashboard and widget definitions on deployment.
Uses API-wins reconciliation: records carry ``last_modified_via``
(``seed`` | ``api``); the seed overwrites only if the record was never
API-modified or the seed sets ``force: true``. Any overwrite snapshots
history first.

Called by the CDK Provider framework — the Provider handles CloudFormation
response lifecycle. This handler returns a physical resource ID on success
or raises on failure.

"""

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import boto3
from boto3.dynamodb.conditions import Key

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

_DEFINITIONS_PATH = Path(__file__).parent / "definitions.json"

_PLATFORM_PK = "PLATFORM"
_PLATFORM_DEFAULT_SK = "DASHBOARD#default"
_PLATFORM_DEFAULT_HISTORY_PREFIX = "DASHBOARD#default#v"
_WIDGETDEF_SK_PREFIX = "WIDGETDEF#"
_HISTORY_CAP = 5


def _load_definitions() -> dict[str, Any]:
    """Load the seed definitions from the bundled JSON asset."""
    return json.loads(_DEFINITIONS_PATH.read_text())


def _compute_hash(definitions: dict[str, Any]) -> str:
    """Compute a content hash of the definitions for change detection."""
    content = json.dumps(definitions, sort_keys=True).encode("utf-8")
    return hashlib.sha256(content).hexdigest()[:16]


def _utc_iso() -> str:
    """Return current UTC time in ISO-8601."""
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _snapshot_history(table: Any, pk: str, history_prefix: str, version: int, item: dict) -> None:
    """Snapshot an item to a versioned history record."""
    history_sk = f"{history_prefix}{version}"
    history_item = {k: v for k, v in item.items() if k not in ("PK", "SK", "entity_type")}
    history_item["PK"] = pk
    history_item["SK"] = history_sk
    history_item["entity_type"] = "GOVERNANCE_HISTORY"
    history_item["snapshot_version"] = version
    history_item["snapshot_at"] = _utc_iso()
    table.put_item(Item=history_item)


def _prune_history(table: Any, pk: str, history_prefix: str) -> None:
    """Delete history records beyond the cap (keep the 5 highest versions).

    The SK stores the version as ``...#v{n}`` so DynamoDB string ordering
    misplaces multi-digit versions (v9 > v10) — sort numerically by
    ``snapshot_version`` instead.
    """
    items: list = []
    kwargs = {
        "KeyConditionExpression": (Key("PK").eq(pk) & Key("SK").begins_with(history_prefix)),
    }
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key
    items.sort(key=lambda i: int(i.get("snapshot_version", 0)), reverse=True)
    for item in items[_HISTORY_CAP:]:
        table.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})


def _should_overwrite(existing: dict | None, force: bool) -> bool:
    """Determine whether the seed should overwrite an existing record.

    API-wins reconciliation:
    - Record does not exist → write it.
    - Record exists with last_modified_via == "seed" → overwrite.
    - Record exists with last_modified_via == "api" → skip UNLESS force.
    """
    if existing is None:
        return True
    last_modified = existing.get("last_modified_via", "seed")
    if last_modified == "seed":
        return True
    return force


def _seed_platform_default(
    table: Any, definitions: dict[str, Any], seed_hash: str, force: bool
) -> None:
    """Seed or update the platform default dashboard."""
    existing = table.get_item(Key={"PK": _PLATFORM_PK, "SK": _PLATFORM_DEFAULT_SK}).get("Item")

    if not _should_overwrite(existing, force):
        logger.info("Platform default was API-modified — skipping (force=%s)", force)
        return

    if existing is None:
        # Fresh create
        now = _utc_iso()
        pd_config = definitions["platform_default"]
        item = {
            "PK": _PLATFORM_PK,
            "SK": _PLATFORM_DEFAULT_SK,
            "entity_type": "GOVERNANCE_DASHBOARD",
            "widgets": pd_config["widgets"],
            "layouts": pd_config["layouts"],
            "enforcement": pd_config["enforcement"],
            "version": 1,
            "last_modified_via": "seed",
            "seed_hash": seed_hash,
            "created_at": now,
            "updated_at": now,
        }
        table.put_item(Item=item)
        logger.info("Platform default created (fresh seed)")
    else:
        # Check if hash changed (no-op if unchanged)
        if existing.get("seed_hash") == seed_hash and not force:
            logger.info("Platform default seed hash unchanged — no-op")
            return

        # Snapshot history before overwriting
        current_version = int(existing.get("version", 1))
        _snapshot_history(
            table, _PLATFORM_PK, _PLATFORM_DEFAULT_HISTORY_PREFIX, current_version, existing
        )

        now = _utc_iso()
        pd_config = definitions["platform_default"]
        item = {
            "PK": _PLATFORM_PK,
            "SK": _PLATFORM_DEFAULT_SK,
            "entity_type": "GOVERNANCE_DASHBOARD",
            "widgets": pd_config["widgets"],
            "layouts": pd_config["layouts"],
            "enforcement": pd_config["enforcement"],
            "version": current_version + 1,
            "last_modified_via": "seed",
            "seed_hash": seed_hash,
            "created_at": existing.get("created_at", now),
            "updated_at": now,
        }
        table.put_item(Item=item)
        _prune_history(table, _PLATFORM_PK, _PLATFORM_DEFAULT_HISTORY_PREFIX)
        logger.info(
            "Platform default updated (version %d → %d)",
            current_version,
            current_version + 1,
        )


def _seed_widget_definitions(
    table: Any, definitions: dict[str, Any], seed_hash: str, force: bool
) -> None:
    """Seed or update widget definition records."""
    widget_defs = definitions.get("widget_definitions", {})

    for widget_type, defn in widget_defs.items():
        sk = f"{_WIDGETDEF_SK_PREFIX}{widget_type}"
        existing = table.get_item(Key={"PK": _PLATFORM_PK, "SK": sk}).get("Item")

        if not _should_overwrite(existing, force):
            logger.info(
                "Widget definition '%s' was API-modified — skipping (force=%s)",
                widget_type,
                force,
            )
            continue

        if existing is not None and existing.get("seed_hash") == seed_hash and not force:
            logger.info("Widget definition '%s' seed hash unchanged — no-op", widget_type)
            continue

        now = _utc_iso()
        item = {
            "PK": _PLATFORM_PK,
            "SK": sk,
            "entity_type": "WIDGET_DEFINITION",
            "type": widget_type,
            "title": defn["title"],
            "description": defn["description"],
            "icon": defn["icon"],
            "default_size": defn["default_size"],
            "min_size": defn["min_size"],
            "max_size": defn["max_size"],
            "config_schema": defn["config_schema"],
            "filter_schema": defn["filter_schema"],
            "data_source_permission": defn.get("data_source_permission"),
            "available": defn["available"],
            "default_config": defn["default_config"],
            "last_modified_via": "seed",
            "seed_hash": seed_hash,
            "created_at": existing.get("created_at", now) if existing else now,
            "updated_at": now,
        }
        table.put_item(Item=item)
        action = "updated" if existing else "created"
        logger.info("Widget definition '%s' %s", widget_type, action)


# ---------------------------------------------------------------------------
# Provider framework handler
# ---------------------------------------------------------------------------


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by CDK Provider framework.

    The Provider framework handles CloudFormation response lifecycle.
    This handler processes Create/Update/Delete request types.
    """
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})
    table_name = props.get("TableName", "")
    definitions_hash = props.get("DefinitionsHash", "unknown")

    physical_resource_id = "seed-dashboard-definitions"

    logger.info(
        "Handling %s on table %s (definitions_hash=%s)",
        request_type,
        table_name,
        definitions_hash,
    )

    if request_type in ("Create", "Update"):
        dynamodb = boto3.resource("dynamodb")
        table = dynamodb.Table(table_name)

        definitions = _load_definitions()
        seed_hash = _compute_hash(definitions)
        force = definitions.get("force", False)

        # On Update triggered by hash change, treat as potential content change
        if request_type == "Update":
            logger.info("Update detected — reconciling with API-wins semantics")

        _seed_platform_default(table, definitions, seed_hash, force)
        _seed_widget_definitions(table, definitions, seed_hash, force)

        logger.info("Seeding complete (force=%s, hash=%s)", force, seed_hash)

    elif request_type == "Delete":
        logger.info("Delete request — seed records are retained")

    return {"PhysicalResourceId": physical_resource_id}
