#!/usr/bin/env python3
"""Refill the asset-search projection: one asset event per asset, straight to the indexer queue.

A new ``ASSET_REVISION`` starts empty, and so does a projection that lost its documents for
any other reason; nothing refills it on its own. This sends one ``AssetMetadataUpdated`` per
asset core in the assets table to the asset indexer's queue (``<prefix>-<env>-assets-index``).
The indexer re-reads each asset and rebuilds its whole document with its own lifecycle state,
so the replay is idempotent and safe to run twice.

The events go to the QUEUE, not to the event bus. In a Region where the app bus runs on
EventsV2 (us-east-1 among them), the indexer subscribes to the V2 bus and nothing bridges the
classic ``<prefix>-<env>-events`` bus into it, so an event put on the classic bus reaches no
indexer. The queue is fed the same envelope in every Region.

Read-only until ``--apply``. Usage::

    python scripts/replay-asset-search.py --profile <p> --prefix m2 --env dev
    python scripts/replay-asset-search.py --profile <p> --prefix m2 --env dev --apply
    python scripts/replay-asset-search.py --profile <p> --prefix m2 --env dev --tenant default --apply

Procedure: openwiki/runbooks/runbook-search-projection-reindex.md ("Refilling the asset
projection").
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import UTC, datetime

import boto3


def asset_ids(dynamodb, table: str, tenant: str | None) -> list[tuple[str, str]]:
    """``(tenant_id, asset_id)`` for every asset core (one per asset, every lifecycle state)."""
    expression = "entity_type = :core"
    values: dict = {":core": {"S": "asset_core"}}
    if tenant:
        expression += " AND tenant_id = :tenant"
        values[":tenant"] = {"S": tenant}
    kwargs = {
        "TableName": table,
        "FilterExpression": expression,
        "ExpressionAttributeValues": values,
        "ProjectionExpression": "tenant_id, asset_id",
    }
    out: list[tuple[str, str]] = []
    while True:
        page = dynamodb.scan(**kwargs)
        for item in page.get("Items", []):
            tenant_id = item.get("tenant_id", {}).get("S")
            asset_id = item.get("asset_id", {}).get("S")
            if tenant_id and asset_id:
                out.append((tenant_id, asset_id))
        if "LastEvaluatedKey" not in page:
            return out
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def envelope(
    tenant_id: str, asset_id: str, *, account: str, region: str, reason: str
) -> dict:
    """The classic EventBridge envelope the indexer reads from its queue."""
    return {
        "version": "0",
        "id": f"replay-{uuid.uuid4()}",
        "detail-type": "AssetMetadataUpdated",
        "source": "media-lake.assets",
        "account": account,
        "time": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "region": region,
        "resources": [],
        # tenant_id is snake_case and required; the indexer rejects an event without it.
        "detail": {"tenant_id": tenant_id, "asset_id": asset_id, "reason": reason},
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
    ap.add_argument("--tenant", help="only this tenant (default: every tenant)")
    ap.add_argument(
        "--reason", default="reindex-asset-search", help="recorded on each event"
    )
    ap.add_argument(
        "--apply", action="store_true", help="send the events (default: count only)"
    )
    args = ap.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)
    table = f"{args.prefix}-{args.env}-assets"
    queue_name = f"{args.prefix}-{args.env}-assets-index"
    ids = asset_ids(session.client("dynamodb"), table, args.tenant)
    tenants = sorted({tenant for tenant, _ in ids})
    print(f"{len(ids)} assets in {table} across {len(tenants)} tenant(s)")
    if not args.apply:
        print(f"dry run: would send {len(ids)} AssetMetadataUpdated to {queue_name}")
        return 0

    account = session.client("sts").get_caller_identity()["Account"]
    sqs = session.client("sqs")
    queue_url = sqs.get_queue_url(QueueName=queue_name)["QueueUrl"]
    sent = failed = 0
    for start in range(0, len(ids), 10):
        entries = [
            {
                "Id": str(n),
                "MessageBody": json.dumps(
                    envelope(
                        t, a, account=account, region=args.region, reason=args.reason
                    )
                ),
            }
            for n, (t, a) in enumerate(ids[start : start + 10])
        ]
        response = sqs.send_message_batch(QueueUrl=queue_url, Entries=entries)
        sent += len(response.get("Successful", []))
        failed += len(response.get("Failed", []))
    print(f"sent {sent}, failed {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
