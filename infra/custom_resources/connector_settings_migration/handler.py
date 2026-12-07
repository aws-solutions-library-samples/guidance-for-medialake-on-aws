"""Connector settings migration — move every S3 connector onto declared settings.

The S3 connector version in the catalog declares its settings, and every path
that runs a connector (sync, browse, upload, edit, upgrade) now reads the record's
``config`` and validates it against its version's declaration. Records written
before carry their settings as top-level attributes and run a version that declares
nothing, so none of those paths would accept them.

This custom resource runs once per environment (per ``Revision``), after the
connectors service and the managed-intake seed have deployed (``infra/app.py`` orders
the stacks). For every S3
connector record that still needs it — no ``config``, a legacy settings attribute,
or a Worker not on the target version — it invokes the connector provisioning worker
with ``action=migrate-settings``, which derives and validates the settings, removes
the legacy attributes, upgrades the Worker and re-creates its full-sync schedule
(``backend/src/connectors/api/provisioning_worker.py``).

Run as a Provider-framework resource with ``isComplete`` polling, a bounded batch
per poll. Progress lives in the connectors table (``MIGRATION#CONNECTOR_SETTINGS``
/ ``PROGRESS``, an ``SK`` no connector has), since each poll is a fresh invoke. A
connector that cannot be migrated is reported in the progress item and the logs,
never retried in a loop, and does not fail the deploy. A Delete changes nothing.

Environment: ``CONNECTORS_TABLE_NAME``, ``CONNECTOR_PROVISIONING_FN_ARN``,
``S3_TARGET_VERSION``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from decimal import Decimal
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

PROGRESS_KEY = {"PK": "MIGRATION#CONNECTOR_SETTINGS", "SK": "PROGRESS"}
ACTOR = "connector-settings-migration"

#: The record attributes that carried an S3 connector's settings before ``config``
#: (``domain.settings_migration.LEGACY_ATTRIBUTES`` — this Lambda does not carry the
#: connectors domain, so a test pins the two lists together).
LEGACY_ATTRIBUTES = (
    "bucket_name",
    "bucket_region",
    "prefix",
    "iam_role_arn",
    "upload_permission",
    "bucket_ownership",
    "prefix_filter",
    "deduplication_config",
    "processing_config",
    "sync_config",
    "tams_config",
)

#: Migrations per poll — each is a synchronous worker invoke (~10-30 s with an upgrade).
_PER_POLL = 8

#: The provisioning worker's own timeout is 300 s. A worker invoke is waited on for
#: longer than that and never retried: a retry after a client-side timeout would start
#: a second migration of the same connector while the first still runs.
_WORKER_WAIT_S = 330

#: A poll starts another invoke only while one more could still finish in this Lambda.
_RESERVE_MS = (_WORKER_WAIT_S + 30) * 1000

_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

_lambda = None
_ddb = None


def _clients() -> tuple[Any, Any]:
    global _lambda, _ddb  # noqa: PLW0603
    if _lambda is None:
        _lambda = boto3.client(
            "lambda",
            config=Config(read_timeout=_WORKER_WAIT_S, retries={"total_max_attempts": 1}),
        )
        _ddb = boto3.resource("dynamodb")
    return _lambda, _ddb


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"{name} is not configured")
    return value


def _version_tuple(version: str) -> tuple[int, int, int] | None:
    match = _SEMVER.match(version or "")
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


def _needs_migration(item: dict, target: tuple[int, int, int]) -> bool:
    if not isinstance(item.get("config"), dict):
        return True
    if any(name in item for name in LEGACY_ATTRIBUTES):
        return True
    if not item.get("lambda_function_name"):
        return False
    current = _version_tuple(str(item.get("deployed_version", "")).split("#", 1)[-1])
    return current is not None and current != target


def connectors_to_migrate(table: Any, target: str) -> tuple[list[dict], list[dict]]:
    """``(migrate, other_types)``: S3 records that need migrating, and non-S3 records.

    A record of another type predates declared settings too, but has no version that
    declares them in this release; it is reported, not touched.
    """
    target_tuple = _version_tuple(target)
    if target_tuple is None:
        raise RuntimeError(f"S3_TARGET_VERSION {target!r} is not x.y.z")
    migrate: list[dict] = []
    other_types: list[dict] = []
    projection = ", ".join(
        [
            "tenant_id",
            "connector_id",
            "connector_type",
            "deployed_version",
            "lambda_function_name",
            "#s",
            "#c",
            *(f"#l{i}" for i in range(len(LEGACY_ATTRIBUTES))),
        ]
    )
    names = {"#s": "status", "#c": "config", "#sk": "SK"}
    names.update({f"#l{i}": name for i, name in enumerate(LEGACY_ATTRIBUTES)})
    kwargs: dict[str, Any] = {
        "FilterExpression": "#sk = :info",
        "ExpressionAttributeValues": {":info": "INFO"},
        "ExpressionAttributeNames": names,
        "ProjectionExpression": projection,
    }
    while True:
        page = table.scan(**kwargs)
        for item in page.get("Items", []):
            if str(item.get("status", "")) == "deleted":
                continue
            ref = {
                "tenantId": str(item.get("tenant_id", "")),
                "connectorId": str(item.get("connector_id", "")),
            }
            if not (ref["tenantId"] and ref["connectorId"]):
                continue
            connector_type = str(item.get("connector_type") or "s3")
            if connector_type != "s3":
                other_types.append({**ref, "type": connector_type})
            elif _needs_migration(item, target_tuple):
                migrate.append({**ref, "from": str(item.get("deployed_version", ""))})
        if "LastEvaluatedKey" not in page:
            return migrate, other_types
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _invoke(lambda_client: Any, arn: str, payload: dict) -> dict:
    response = lambda_client.invoke(
        FunctionName=arn, InvocationType="RequestResponse", Payload=json.dumps(payload).encode()
    )
    body = json.loads(response["Payload"].read() or b"{}")
    if response.get("FunctionError"):
        raise RuntimeError(f"{arn} failed: {json.dumps(body)[:800]}")
    return body


def on_event(event: dict, _context: Any) -> dict:
    physical_id = event.get("PhysicalResourceId") or "connector-settings-migration"
    if event.get("RequestType") == "Delete":
        return {"PhysicalResourceId": physical_id}
    _lambda_client, ddb = _clients()
    table = ddb.Table(_env("CONNECTORS_TABLE_NAME"))
    migrate, other_types = connectors_to_migrate(table, _env("S3_TARGET_VERSION"))
    logger.info(
        "Connector settings migration started: %d S3 connectors to migrate, %d of another type",
        len(migrate),
        len(other_types),
    )
    table.put_item(
        Item={
            **PROGRESS_KEY,
            "state": "running",
            "startedAt": int(time.time()),
            "targetVersion": _env("S3_TARGET_VERSION"),
            "pending": migrate,
            "migrated": [],
            "failed": [],
            "otherTypes": other_types,
        }
    )
    return {"PhysicalResourceId": physical_id}


def _time_left_ms(context: Any) -> float:
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    return float(remaining()) if callable(remaining) else float("inf")


def is_complete(event: dict, context: Any) -> dict:
    if event.get("RequestType") == "Delete":
        return {"IsComplete": True}
    lambda_client, ddb = _clients()
    table = ddb.Table(_env("CONNECTORS_TABLE_NAME"))
    progress = table.get_item(Key=PROGRESS_KEY, ConsistentRead=True).get("Item") or {}
    if progress.get("state") == "done":
        return {"IsComplete": True}

    pending: list[dict] = list(progress.get("pending") or [])
    migrated: list[dict] = list(progress.get("migrated") or [])
    failed: list[dict] = list(progress.get("failed") or [])
    attempted = 0
    for ref in pending[:_PER_POLL]:
        if attempted and _time_left_ms(context) < _RESERVE_MS:
            break
        attempted += 1
        try:
            result = _invoke(
                lambda_client,
                _env("CONNECTOR_PROVISIONING_FN_ARN"),
                {
                    "action": "migrate-settings",
                    "tenantId": ref["tenantId"],
                    "connectorId": ref["connectorId"],
                    "targetVersion": _env("S3_TARGET_VERSION"),
                    "userId": ACTOR,
                },
            )
        except (BotoCoreError, ClientError, RuntimeError, ValueError) as exc:
            # A timed-out, refused or unreadable invoke is this connector's failure,
            # not the deploy's.
            logger.error("Connector settings migration failed: %s %s", ref, exc)
            failed.append({**ref, "error": str(exc)[:400]})
            continue
        # As DynamoDB stores it: numbers as Decimal, anything else as text.
        entry = {**ref, **json.loads(json.dumps(result, default=str), parse_float=Decimal)}
        if result.get("status") == "failed":
            logger.error("Connector not migrated: %s", entry)
            failed.append(entry)
        else:
            migrated.append(entry)
    pending = pending[attempted:]

    if pending:
        table.update_item(
            Key=PROGRESS_KEY,
            UpdateExpression="SET pending = :p, migrated = :m, failed = :f",
            ExpressionAttributeValues={":p": pending, ":m": migrated, ":f": failed},
        )
        return {"IsComplete": False}

    table.put_item(
        Item={
            **progress,
            **PROGRESS_KEY,
            "state": "done",
            "pending": [],
            "migrated": migrated,
            "failed": failed,
            "finishedAt": int(time.time()),
        }
    )
    logger.info(
        "Connector settings migration done: migrated=%d failed=%d other-type=%d",
        len(migrated),
        len(failed),
        len(progress.get("otherTypes") or []),
    )
    return {
        "IsComplete": True,
        "Data": {"Migrated": str(len(migrated)), "Failed": str(len(failed))},
    }
