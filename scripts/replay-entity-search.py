#!/usr/bin/env python3
"""Refill the entity-search projection after an ENTITY_REVISION bump.

A new revision starts empty, and the entity search indexer is fed by entity events, so
nothing refills it on its own. This sends one ``EntityUpdated`` per live entity (every
``CORE`` row in the entities data table) to the indexer's queue. The indexer reconciles each
from the authoritative row, so the replay is idempotent and safe to run twice: Trash entities
get the minimal document, purging or absent ones none.

Read-only until ``--apply``. Usage::

    python scripts/replay-entity-search.py --profile <p> --prefix m2 --env dev
    python scripts/replay-entity-search.py --profile <p> --prefix m2 --env dev --apply

``--ids-file`` replays only the listed entity ids (one per line) in ``--tenant``. An id with
no ``CORE`` row is reconciled to "absent", so this is also how a search document that
outlived its entity is removed: the indexer deletes it.

Procedure: openwiki/runbooks/runbook-search-projection-reindex.md ("entity-search").
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid

import boto3


def entity_ids(dynamodb, table: str) -> list[tuple[str, str]]:
    """``(tenant_id, entity_id)`` for every ``CORE`` row (one per entity)."""
    out: list[tuple[str, str]] = []
    kwargs = {
        "TableName": table,
        "FilterExpression": "SK = :core",
        "ExpressionAttributeValues": {":core": {"S": "CORE"}},
        "ProjectionExpression": "tenant_id, entity_id",
    }
    while True:
        page = dynamodb.scan(**kwargs)
        for item in page.get("Items", []):
            tenant = item.get("tenant_id", {}).get("S")
            entity = item.get("entity_id", {}).get("S")
            if tenant and entity:
                out.append((tenant, entity))
        if "LastEvaluatedKey" not in page:
            return out
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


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
    ap.add_argument("--apply", action="store_true", help="send the events (default: count only)")
    ap.add_argument("--ids-file", help="replay only these entity ids, one per line")
    ap.add_argument("--tenant", default="default", help="tenant of --ids-file (default: default)")
    args = ap.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    table = f"{args.prefix}-{args.env}-entities-data"
    queue_name = f"{args.prefix}-{args.env}-entities-index"
    if args.ids_file:
        with open(args.ids_file, encoding="utf-8") as handle:
            listed = [line.strip() for line in handle if line.strip()]
        ids = [(args.tenant, entity) for entity in dict.fromkeys(listed)]
        print(f"{len(ids)} entities listed in {args.ids_file}")
    else:
        ids = entity_ids(session.client("dynamodb"), table)
        print(f"{len(ids)} entities in {table}")
    if not args.apply:
        print(f"dry run: would send {len(ids)} EntityUpdated to {queue_name}")
        return 0

    sqs = session.client("sqs")
    queue_url = sqs.get_queue_url(QueueName=queue_name)["QueueUrl"]
    sent = failed = 0
    for start in range(0, len(ids), 10):
        entries = []
        for n, (tenant, entity) in enumerate(ids[start : start + 10]):
            envelope = {
                "id": f"replay-{uuid.uuid4()}",
                "source": "media-lake.entities",
                "detail-type": "EntityUpdated",
                "detail": {"tenant_id": tenant, "entity_id": entity},
            }
            entries.append({"Id": str(n), "MessageBody": json.dumps(envelope)})
        response = sqs.send_message_batch(QueueUrl=queue_url, Entries=entries)
        sent += len(response.get("Successful", []))
        failed += len(response.get("Failed", []))
    print(f"sent {sent}, failed {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
