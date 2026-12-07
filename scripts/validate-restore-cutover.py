#!/usr/bin/env python3
"""Refuse a restored-table cutover while purge tombstones newer than the restore point
have not been applied.

WHY THIS EXISTS

A point-in-time restore of ``entities-data`` brings back whatever existed at the restore
point, including entities that were purged afterwards. Purge is irreversible and, for an
erasure, a legal obligation: cutting traffic over to the restored table would resurrect
people who were erased. The purge tombstones in ``entities-control`` are what remember
that: one PII-free row per purge (``ERASED#{entityId}``: ids, reason, counts and times),
retained until tenant erasure and never rolled back by a restore of the data table.

So before the cutover this script reads the live control table's tombstones and checks that
each purge which the restore point does not already contain has been applied to the
restored data table, meaning the entity's partition is empty there.

A tombstone is **not** covered by the restore point when it was not completed, or was
completed after the restore point, or started after it. Those are checked. One completed at
or before the restore point is already reflected in the restored data and is skipped.

    # Read-only. Exit 0 = safe to cut over; 1 = unapplied purges (refuse); 2 = bad input.
    python scripts/validate-restore-cutover.py \\
        --live-control-table my-env-entities-control \\
        --restored-data-table my-env-entities-data-restored \\
        --restore-point 2026-11-10T08:30:00Z

    # Apply the missing purges to the RESTORED table, then re-check.
    python scripts/validate-restore-cutover.py ... --live-data-table my-env-entities-data --apply

``--apply`` deletes the remaining rows of each unapplied entity's partition from the
restored table only, and refuses to run if that table is the live one. It does not touch the
search, vector, graph or Activity projections: rebuild those from the restored table after the
cutover (runbook-search-projection-reindex.md), which also means a purged entity cannot come
back through them, because it is no longer in the table they rebuild from.

Output names ids and counts only, never entity names.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from typing import Any

#: ``ERASED#{entityId}`` sort key of a purge tombstone (``identity_keys.ERASED``).
ERASED_PREFIX = "ERASED#"
ENTITY_PK = "TENANT#{tenant}#ENTITY#{entity}"

EXIT_OK, EXIT_UNAPPLIED, EXIT_USAGE = 0, 1, 2


def parse_time(value: str) -> datetime:
    """An ISO-8601 instant as an aware UTC datetime; naive input is taken as UTC."""
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _time_or_none(value: Any) -> datetime | None:
    try:
        return parse_time(str(value)) if value else None
    except ValueError:
        return None


def needs_checking(tombstone: dict[str, Any], restore_point: datetime) -> bool:
    """Whether the restore point does NOT already contain this purge.

    Fails closed: a tombstone whose times cannot be read is checked, never skipped.
    """
    if tombstone.get("status") != "completed":
        return True
    completed = _time_or_none(tombstone.get("completed_at"))
    started = _time_or_none(tombstone.get("started_at"))
    if completed is None:
        return True
    return completed > restore_point or (started is not None and started > restore_point)


def read_tombstones(control_table: Any, tenant: str | None = None) -> Iterator[dict[str, Any]]:
    """Every purge tombstone in the live control table (a one-off operator scan)."""
    from boto3.dynamodb.conditions import Attr, Key

    if tenant:
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant}")
            & Key("SK").begins_with(ERASED_PREFIX)
        }
        method = control_table.query
    else:
        kwargs = {
            "FilterExpression": Attr("SK").begins_with(ERASED_PREFIX)
            & Attr("item_type").eq("erasure_record")
        }
        method = control_table.scan
    while True:
        response = method(**kwargs)
        for item in response.get("Items", []):
            if item.get("entity_id") and item.get("tenant_id"):
                yield item
        if not response.get("LastEvaluatedKey"):
            return
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def partition_has_rows(data_table: Any, tenant_id: str, entity_id: str) -> bool:
    from boto3.dynamodb.conditions import Key

    response = data_table.query(
        KeyConditionExpression=Key("PK").eq(ENTITY_PK.format(tenant=tenant_id, entity=entity_id)),
        Limit=1,
        ConsistentRead=True,
        ProjectionExpression="PK, SK",
    )
    return bool(response.get("Items"))


def unapplied_purges(
    tombstones: Iterable[dict[str, Any]], data_table: Any, restore_point: datetime
) -> tuple[list[dict[str, str]], int]:
    """``(unapplied, checked)``: purges the restore point lacks and the restored table still holds."""
    unapplied: list[dict[str, str]] = []
    checked = 0
    for tombstone in tombstones:
        if not needs_checking(tombstone, restore_point):
            continue
        checked += 1
        tenant_id, entity_id = str(tombstone["tenant_id"]), str(tombstone["entity_id"])
        if partition_has_rows(data_table, tenant_id, entity_id):
            unapplied.append(
                {
                    "tenantId": tenant_id,
                    "entityId": entity_id,
                    "reason": str(tombstone.get("reason") or ""),
                    "status": str(tombstone.get("status") or ""),
                }
            )
    return unapplied, checked


def apply_purge(data_table: Any, tenant_id: str, entity_id: str) -> int:
    """Empty one entity's partition in the restored table; returns the rows deleted."""
    from boto3.dynamodb.conditions import Key

    pk = ENTITY_PK.format(tenant=tenant_id, entity=entity_id)
    deleted = 0
    while True:
        page = data_table.query(
            KeyConditionExpression=Key("PK").eq(pk),
            ConsistentRead=True,
            ProjectionExpression="PK, SK",
            Limit=100,
        ).get("Items", [])
        if not page:
            return deleted
        with data_table.batch_writer() as batch:
            for item in page:
                batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
        deleted += len(page)


def validate(
    *,
    control_table: Any,
    data_table: Any,
    restore_point: datetime,
    tenant: str | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Run the check (and, with *apply*, the missing purges, then check again)."""
    tombstones = list(read_tombstones(control_table, tenant))
    unapplied, checked = unapplied_purges(tombstones, data_table, restore_point)
    result: dict[str, Any] = {
        "restorePoint": restore_point.isoformat(),
        "tombstones": len(tombstones),
        "checked": checked,
        "unapplied": unapplied,
        "applied": 0,
    }
    if apply and unapplied:
        for entry in unapplied:
            result["applied"] += apply_purge(data_table, entry["tenantId"], entry["entityId"])
        unapplied, _ = unapplied_purges(tombstones, data_table, restore_point)
        result["unapplied"] = unapplied
    result["safeToCutOver"] = not result["unapplied"]
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--live-control-table", required=True, help="the live entities-control table"
    )
    parser.add_argument(
        "--restored-data-table", required=True, help="the restored entities-data table"
    )
    parser.add_argument("--restore-point", required=True, help="ISO-8601 instant restored to")
    parser.add_argument(
        "--live-data-table", help="the live entities-data table (required with --apply)"
    )
    parser.add_argument("--tenant", help="check one tenant only (a query instead of a scan)")
    parser.add_argument("--region", help="AWS region")
    parser.add_argument(
        "--apply", action="store_true", help="empty unapplied partitions in the restored table"
    )
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    return parser


def main(argv: list[str] | None = None, *, resource: Any = None) -> int:
    args = _parser().parse_args(argv)
    try:
        restore_point = parse_time(args.restore_point)
    except ValueError:
        print(
            f"error: --restore-point {args.restore_point!r} is not an ISO-8601 instant",
            file=sys.stderr,
        )
        return EXIT_USAGE
    if args.apply:
        if not args.live_data_table:
            print(
                "error: --apply requires --live-data-table, to prove it is not the target",
                file=sys.stderr,
            )
            return EXIT_USAGE
        if args.restored_data_table == args.live_data_table:
            print("error: refusing to apply purges to the live data table", file=sys.stderr)
            return EXIT_USAGE
    if args.restored_data_table == args.live_control_table:
        print(
            "error: the restored data table and the live control table are the same",
            file=sys.stderr,
        )
        return EXIT_USAGE

    if resource is None:
        import boto3

        resource = boto3.resource("dynamodb", region_name=args.region)
    result = validate(
        control_table=resource.Table(args.live_control_table),
        data_table=resource.Table(args.restored_data_table),
        restore_point=restore_point,
        tenant=args.tenant,
        apply=args.apply,
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(
            f"restore point {result['restorePoint']}: {result['tombstones']} tombstones, "
            f"{result['checked']} newer than the restore point"
        )
        if result["applied"]:
            print(f"applied: deleted {result['applied']} rows from the restored table")
        for entry in result["unapplied"]:
            print(
                f"UNAPPLIED  tenant={entry['tenantId']} entity={entry['entityId']} "
                f"reason={entry['reason']} status={entry['status']}"
            )
        print(
            "OK: every purge newer than the restore point is applied; cutover may proceed"
            if result["safeToCutOver"]
            else f"REFUSE: {len(result['unapplied'])} purge(s) are not applied to the restored "
            "table; re-run with --apply or purge them, then validate again"
        )
    return EXIT_OK if result["safeToCutOver"] else EXIT_UNAPPLIED


if __name__ == "__main__":
    sys.exit(main())
