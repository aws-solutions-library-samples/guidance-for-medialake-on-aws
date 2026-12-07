"""DynamoDB data migration: give every pre-version-id representation its first version.

A representation registered before opaque version ids (asset versions) has a
META row with no ``current_version_id`` and an empty ``REPHIST`` history. Everything
that pins or replaces a representation version then fails on it:

* a pipeline trigger observes it with an empty ``versionId``, and presign-url 2.0.0
  refuses a ``representationId`` without a ``representationVersionId``;
* a supersede has no current version row to finalise, so re-registering new bytes
  for it raises.

This tool writes the missing first version through the same domain code a
registration uses (``domain.versions.adopt_unversioned_representation``). Each write
is conditional on META still naming no current version, so it is idempotent and safe
to run while the deployment is live; a representation that gains a version
meanwhile is left alone.

Run it once after deploying the version-id release over a table that already holds
assets. From ``backend/src/assets`` with the shared utilities layer on the path:

    PYTHONPATH=../../../layers/shared-utilities/python \
      python -m migration.backfill_representation_versions --table-name <prefix>-dev-assets --dry-run
    PYTHONPATH=../../../layers/shared-utilities/python \
      python -m migration.backfill_representation_versions --table-name <prefix>-dev-assets
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Iterator

import boto3
from boto3.dynamodb.conditions import Attr

logger = logging.getLogger(__name__)

_ASSET_PK = "TENANT#{tenant}#ASSET#{asset}"


def parse_meta_key(pk: str, sk: str) -> tuple[str, str, str] | None:
    """``(tenant_id, asset_id, representation_id)`` of a representation META row's keys.

    ``None`` for any other row (a component, a location, another partition).
    """
    if not (pk.startswith("TENANT#") and sk.startswith("REP#") and sk.endswith("#META")):
        return None
    tenant_and_asset = pk[len("TENANT#") :]
    tenant_id, sep, asset_id = tenant_and_asset.partition("#ASSET#")
    rep_id = sk[len("REP#") : -len("#META")]
    if not sep or not tenant_id or not asset_id or "#" in asset_id or not rep_id or "#" in rep_id:
        return None
    return tenant_id, asset_id, rep_id


def unversioned_representations(table) -> Iterator[tuple[str, str, str]]:
    """Every representation META with no ``current_version_id``, across tenants.

    Source renditions (``REP#rep-rend-``) are left out: the connector's snapshot writes
    own their rows and keep no version history. An offline, operator-run sweep: it
    reads by attribute, not by tenant partition.
    """
    kwargs = {
        "FilterExpression": Attr("entity_type").eq("representation")
        & Attr("SK").begins_with("REP#")
        & ~Attr("SK").begins_with("REP#rep-rend-")
        & Attr("current_version_id").not_exists(),
        "ProjectionExpression": "PK, SK",
    }
    while True:
        page = table.scan(**kwargs)
        for item in page.get("Items", []):
            parsed = parse_meta_key(str(item.get("PK", "")), str(item.get("SK", "")))
            if parsed is not None:
                yield parsed
        last = page.get("LastEvaluatedKey")
        if not last:
            return
        kwargs["ExclusiveStartKey"] = last


def run(table_name: str, *, dry_run: bool, region: str | None = None) -> dict[str, int]:
    """Backfill every unversioned representation in ``table_name``; the counts."""
    from domain.versions import adopt_unversioned_representation  # noqa: PLC0415
    from infra.repositories import AssetRepository  # noqa: PLC0415

    table = boto3.resource("dynamodb", region_name=region).Table(table_name)
    repo = AssetRepository(table_name)
    counts = {"found": 0, "adopted": 0, "skipped": 0, "failed": 0}
    for tenant_id, asset_id, rep_id in unversioned_representations(table):
        counts["found"] += 1
        if dry_run:
            print(f"would adopt {tenant_id}/{asset_id}/{rep_id}")
            continue
        try:
            version_id = adopt_unversioned_representation(
                repo, tenant_id=tenant_id, asset_id=asset_id, rep_id=rep_id
            )
        except Exception as exc:  # noqa: BLE001 - report and continue; a re-run retries it
            counts["failed"] += 1
            print(f"FAILED {tenant_id}/{asset_id}/{rep_id}: {exc}", file=sys.stderr)
            continue
        if version_id is None:
            counts["skipped"] += 1
        else:
            counts["adopted"] += 1
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--table-name", required=True, help="the assets table, e.g. <prefix>-assets"
    )
    parser.add_argument("--region", default=None)
    parser.add_argument("--dry-run", action="store_true", help="list what would be adopted")
    args = parser.parse_args(argv)
    counts = run(args.table_name, dry_run=args.dry_run, region=args.region)
    print(
        f"found={counts['found']} adopted={counts['adopted']} "
        f"skipped={counts['skipped']} failed={counts['failed']}"
        + (" (dry run)" if args.dry_run else "")
    )
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
