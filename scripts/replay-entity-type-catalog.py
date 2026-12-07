#!/usr/bin/env python3
"""Refill the entity-type and relationship-type catalogs from the Schema Service's blocks.

The Entity Service keeps its own ``ENTITYTYPE#`` / ``RELTYPE#`` rows in the entities control
table, projected by the ``project_schema_types`` worker from ``BlockVersionPublished``. A publish
is the only thing that writes them. When the control table is new (the entity-provenance
redeploy creates ``entities-control`` empty) every type the Schema Service already holds as
published is missing from the catalog, and nothing republishes it. Every entity write that names
a type then fails, for example ``Relationship type 'performed-by' not found or not published``.

This sends one ``BlockVersionPublished`` per active entity or relationship block, for the
block's highest active major, straight to the worker's queue
(``<prefix>-<env>-entities-project-schema-types``). It does not go through the event bus, so the
other publish consumers (search mappings, segment eligibility) are not re-driven, and it works in
EventsV2 Regions too. The detail is built from the same rows the publish route reads: the block's
current presentation and the version's relationship contract, key policy and content hash.

The worker's writes are idempotent and its entity-type write is conditional on ``updated_at``,
so running this twice is safe. ``updated_at`` is the later of the block's ``updated_at`` and the
version's ``published_at``, so a replay never reverts a newer presentation edit.

Read-only until ``--apply``. Usage::

    python scripts/replay-entity-type-catalog.py --profile <p> --prefix m2 --env dev
    python scripts/replay-entity-type-catalog.py --profile <p> --prefix m2 --env dev --apply

Procedure: openwiki/runbooks/runbook-search-projection-reindex.md ("Refill the entity type
catalogs").
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.types import TypeDeserializer

#: The scopes the type catalog projects. Asset and collection blocks are not types here.
TYPE_SCOPES = ("entity", "relationship")
DETAIL_TYPE = "BlockVersionPublished"
SOURCE = "media-lake.schema"

_deserializer = TypeDeserializer()


def _plain(value: Any) -> Any:
    """DynamoDB values as JSON values: ``Decimal`` becomes ``int`` or ``float``."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list | set | tuple):
        return [_plain(v) for v in value]
    return value


def block_rows(dynamodb, table: str) -> tuple[list[dict], list[dict]]:
    """Every ``Block`` and ``BlockVersion`` row in the schema table."""
    blocks: list[dict] = []
    versions: list[dict] = []
    kwargs: dict[str, Any] = {
        "TableName": table,
        "FilterExpression": "begins_with(SK, :b)",
        "ExpressionAttributeValues": {":b": {"S": "BLOCK#"}},
    }
    while True:
        page = dynamodb.scan(**kwargs)
        for raw in page.get("Items", []):
            item = _plain({k: _deserializer.deserialize(v) for k, v in raw.items()})
            if item.get("Type") == "Block":
                blocks.append(item)
            elif item.get("Type") == "BlockVersion":
                versions.append(item)
        if "LastEvaluatedKey" not in page:
            return blocks, versions
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def publish_details(
    blocks: list[dict], versions: list[dict]
) -> tuple[list[dict], list[str]]:
    """One publish detail per active type block, and a line for each block left out."""
    by_block: dict[tuple[str, str], list[dict]] = {}
    for version in versions:
        key = (str(version.get("tenant_id")), str(version.get("block_id")))
        by_block.setdefault(key, []).append(version)

    details: list[dict] = []
    skipped: list[str] = []
    for block in sorted(
        blocks, key=lambda b: (str(b.get("tenant_id")), str(b.get("namespace")))
    ):
        scope = str(block.get("scope") or "")
        if scope not in TYPE_SCOPES:
            continue
        tenant = str(block.get("tenant_id") or "")
        name = f"{tenant} {block.get('namespace')}"
        if block.get("status") != "active":
            skipped.append(f"{name}: block is {block.get('status')}")
            continue
        active = [
            v
            for v in by_block.get((tenant, str(block.get("block_id"))), [])
            if v.get("status") == "active" and v.get("published_at")
        ]
        if not active:
            skipped.append(f"{name}: no published active major")
            continue
        version = max(active, key=lambda v: int(v.get("major") or 0))
        stamps = [
            str(s) for s in (block.get("updated_at"), version.get("published_at")) if s
        ]
        details.append(
            {
                "block_id": block["block_id"],
                "tenant_id": tenant,
                "namespace": block.get("namespace") or "",
                "major": int(version.get("major") or 0),
                "plane": block.get("plane") or "asset",
                "scope": scope,
                "display_name": block.get("display_name") or "",
                "presentation": block.get("presentation") or {},
                "relationship": (version.get("relationship") or {})
                if scope == "relationship"
                else {},
                "key_policy": list(version.get("key_policy") or []),
                "content_hash": version.get("content_hash") or "",
                "updated_at": max(stamps),
            }
        )
    return details, skipped


def envelope(detail: dict, now: str) -> dict:
    """The EventBridge envelope the worker reads off its queue."""
    return {
        "id": f"replay-{uuid.uuid4()}",
        "source": SOURCE,
        "detail-type": DETAIL_TYPE,
        "time": now,
        "detail": detail,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--profile", required=True)
    ap.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or "us-east-1",
    )
    ap.add_argument("--prefix", required=True, help="resource prefix, for example m2")
    ap.add_argument("--env", required=True, help="environment, for example dev")
    ap.add_argument(
        "--apply", action="store_true", help="send the events (default: list only)"
    )
    args = ap.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    table = f"{args.prefix}-{args.env}-schema"
    queue_name = f"{args.prefix}-{args.env}-entities-project-schema-types"
    blocks, versions = block_rows(session.client("dynamodb"), table)
    details, skipped = publish_details(blocks, versions)
    for detail in details:
        print(
            f"  {detail['tenant_id']} {detail['scope']:<12} {detail['namespace']} @{detail['major']}"
        )
    for line in skipped:
        print(f"  skipped {line}")
    print(f"{len(details)} type blocks to publish from {table}, {len(skipped)} skipped")
    if not args.apply:
        print(f"dry run: would send {len(details)} {DETAIL_TYPE} to {queue_name}")
        return 0

    sqs = session.client("sqs")
    queue_url = sqs.get_queue_url(QueueName=queue_name)["QueueUrl"]
    now = datetime.now(UTC).isoformat()
    sent = failed = 0
    for start in range(0, len(details), 10):
        entries = [
            {"Id": str(n), "MessageBody": json.dumps(envelope(detail, now))}
            for n, detail in enumerate(details[start : start + 10])
        ]
        response = sqs.send_message_batch(QueueUrl=queue_url, Entries=entries)
        sent += len(response.get("Successful", []))
        failed += len(response.get("Failed", []))
    print(f"sent {sent}, failed {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
